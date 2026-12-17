#!/usr/bin/env python3
"""Analyze split audio, write MIDI note drafts, and flag uncertain pitch sections."""
import argparse
from collections import Counter
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SAMPLE_RATE = 22050
FRAME_SIZE = 8192
HOP_SIZE = 220
PITCHES = range(21, 97)
PITCH_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def prepare_numpy():
    try:
        import numpy
        return numpy
    except ImportError:
        try:
            from stems import demucs_candidates
            for executable in demucs_candidates():
                python = Path(executable).resolve().parent / "python"
                if not python.is_file() or Path(sys.executable).resolve() == python.resolve():
                    continue
                probe = subprocess.run([str(python), "-I", "-c", "import numpy"],
                                       capture_output=True, check=False, timeout=20)
                if probe.returncode == 0:
                    os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass
        raise RuntimeError(
            "逐轨分析需要 NumPy 和 FFmpeg。请使用安装有 NumPy 的 Python，"
            "或先配置本地 Demucs Python 环境。"
        )


def decode_mono(path):
    result = subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-xerror", "-i", str(path),
        "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "f32le", "pipe:1",
    ], capture_output=True, check=False, timeout=7200)
    if result.returncode:
        error = result.stderr.decode("utf-8", "replace")[-1600:]
        raise RuntimeError(f"FFmpeg 无法读取 {path}：{error}")
    data = prepare_numpy().frombuffer(result.stdout, dtype="<f4")
    if not data.size or not prepare_numpy().isfinite(data).all():
        raise ValueError(f"音频没有有效样本或含非有限数值：{path}")
    return data


def probe_duration(path):
    result = subprocess.run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ], capture_output=True, text=True, check=False, timeout=20)
    if result.returncode:
        raise RuntimeError(f"FFprobe 无法读取 {path}：{result.stderr.strip()}")
    duration = float(result.stdout.strip())
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"音频时长无效：{path}")
    return duration


def estimate_bpm(rms):
    np = prepare_numpy()
    if len(rms) < 300:
        return 120.0
    flux = np.maximum(np.diff(rms, prepend=rms[0]), 0)
    flux -= flux.mean()
    size = 1 << (len(flux) * 2 - 1).bit_length()
    spectrum = np.fft.rfft(flux, size)
    correlation = np.fft.irfft(spectrum * spectrum.conjugate(), size)[:len(flux)]
    lag_min = round(SAMPLE_RATE / HOP_SIZE * 60 / 180)
    lag_max = round(SAMPLE_RATE / HOP_SIZE * 60 / 60)
    scores = correlation[lag_min:lag_max + 1]
    if scores.size == 0 or scores.max() <= 0:
        return 120.0
    index = int(scores.argmax()) + lag_min
    bpm = 60 * SAMPLE_RATE / HOP_SIZE / index
    return round(float(bpm), 2)


def note_name(number):
    return f"{PITCH_NAMES[number % 12]}{number // 12 - 1}"


def smooth_gaps(mask, maximum_gap=2):
    np = prepare_numpy()
    mask = mask.copy()
    zeros = np.flatnonzero(~mask)
    if not len(zeros):
        return mask
    groups = np.split(zeros, np.where(np.diff(zeros) != 1)[0] + 1)
    for group in groups:
        start, end = int(group[0]), int(group[-1]) + 1
        if start > 0 and end < len(mask) and end - start <= maximum_gap:
            mask[start:end] = True
    return mask


def note_candidates(samples, kind):
    np = prepare_numpy()
    frame_count = max(1, math.ceil(max(1, len(samples) - FRAME_SIZE) / HOP_SIZE) + 1)
    frame_rms = np.zeros(frame_count, dtype=np.float32)
    pitched = kind != "drums"
    scores_by_pitch = (
        np.zeros((len(PITCHES), frame_count), dtype=np.float32)
        if pitched else None
    )
    window = np.hanning(FRAME_SIZE).astype(np.float32)
    midi_numbers = list(PITCHES)
    bin_groups = []
    weights = []
    frequencies = np.fft.rfftfreq(FRAME_SIZE, 1 / SAMPLE_RATE)
    spectral_sum = np.zeros(len(frequencies), dtype=np.float64)
    nyquist = SAMPLE_RATE / 2
    if pitched:
        for midi in midi_numbers:
            fundamental = 440 * 2 ** ((midi - 69) / 12)
            harmonics = []
            harmonic_weights = []
            for harmonic in range(1, 9):
                frequency = fundamental * harmonic
                if frequency >= nyquist:
                    break
                center = round(frequency * FRAME_SIZE / SAMPLE_RATE)
                harmonics.append([
                    max(1, center - 1), center,
                    min(FRAME_SIZE // 2, center + 1),
                ])
                harmonic_weights.append(1 / harmonic ** 0.85)
            bin_groups.append(harmonics)
            weights.append(harmonic_weights)
    for offset in range(0, frame_count, 384):
        count = min(384, frame_count - offset)
        starts = np.arange(offset, offset + count) * HOP_SIZE
        frames = np.zeros((count, FRAME_SIZE), dtype=np.float32)
        for row, start in enumerate(starts):
            chunk = samples[start:min(start + FRAME_SIZE, len(samples))]
            frames[row, :len(chunk)] = chunk
        windowed = frames * window
        frame_rms[offset:offset + count] = np.sqrt(np.mean(windowed ** 2, axis=1))
        spectra = np.abs(np.fft.rfft(windowed, axis=1))
        spectral_sum += spectra.sum(axis=0)
        if not pitched:
            continue
        for pitch_index, harmonics in enumerate(bin_groups):
            if not harmonics:
                continue
            salience = np.zeros(count, dtype=np.float32)
            for harmonic_index, bins in enumerate(harmonics):
                strength = np.max(spectra[:, bins], axis=1)
                salience += strength * weights[pitch_index][harmonic_index]
            scores_by_pitch[pitch_index, offset:offset + count] = (
                salience / sum(weights[pitch_index])
            )
    spectral_total = float(spectral_sum.sum())
    timbre = {
        "spectral_centroid_hz": round(
            float(np.dot(spectral_sum, frequencies) / max(spectral_total, 1e-12)), 1
        ),
        "spectral_rolloff_85_hz": round(float(frequencies[
            min(len(frequencies) - 1,
                int(np.searchsorted(np.cumsum(spectral_sum), spectral_total * 0.85)))
        ]), 1),
    }
    notes = []
    if kind == "drums":
        floor = max(float(frame_rms.max()) * 0.025, 0.0003)
        flux = np.maximum(frame_rms - np.roll(frame_rms, 1), 0)
        flux[0] = 0
        threshold = max(float(flux.max()) * 0.2, float(np.quantile(flux, 0.997)))
        onset_frames = []
        for frame in range(1, len(flux) - 1):
            if flux[frame] >= threshold and flux[frame] > flux[frame - 1] and flux[frame] >= flux[frame + 1]:
                if not onset_frames or frame - onset_frames[-1] >= 7:
                    onset_frames.append(frame)
        for frame in onset_frames:
            segment = samples[frame * HOP_SIZE:min(frame * HOP_SIZE + int(SAMPLE_RATE * 0.06), len(samples))]
            if frame_rms[frame] < floor or not len(segment):
                continue
            size = 1 << (len(segment) - 1).bit_length()
            spectrum = np.abs(np.fft.rfft(segment * np.hanning(len(segment)), size))
            frequencies = np.fft.rfftfreq(size, 1 / SAMPLE_RATE)
            centroid = float((spectrum * frequencies).sum() / max(spectrum.sum(), 1e-9))
            low = float(spectrum[frequencies < 160].sum())
            high = float(spectrum[frequencies > 5500].sum())
            pitch = 36 if low > high * 1.25 else 42 if centroid > 5000 else 38
            velocity = max(1, min(127, round(48 + 40 * float(flux[frame] / max(flux.max(), 1e-12)))))
            notes.append({
                "pitch": pitch, "name": note_name(pitch),
                "start_seconds": round(frame * HOP_SIZE / SAMPLE_RATE, 4),
                "end_seconds": round(frame * HOP_SIZE / SAMPLE_RATE + 0.08, 4),
                "relative_strength": round(min(1.0, float(flux[frame] / max(threshold, 1e-12))), 3),
                "estimated": True, "velocity": velocity,
            })
        return notes, frame_rms, timbre

    frame_max = scores_by_pitch.max(axis=0)
    floor = max(float(frame_rms.max()) * 0.01, 0.00015)
    max_polyphony = {"bass": 3, "vocals": 4, "other": 6}.get(kind, 5)
    active = scores_by_pitch >= np.maximum(frame_max[None, :] * 0.21, floor)
    active &= frame_rms[None, :] >= max(float(frame_rms.max()) * 0.018, 0.0002)
    selected = np.argpartition(scores_by_pitch, -max_polyphony, axis=0)[-max_polyphony:]
    limited = np.zeros_like(active)
    frames = np.arange(frame_count)
    for row in range(max_polyphony):
        limited[selected[row], frames] = True
    active &= limited
    for pitch_index, midi in enumerate(midi_numbers):
        mask = smooth_gaps(active[pitch_index], 3)
        changes = np.diff(np.pad(mask.astype(np.int8), (1, 1)))
        starts = np.flatnonzero(changes == 1)
        ends = np.flatnonzero(changes == -1)
        for start, end in zip(starts, ends):
            if end - start < 6:
                continue
            level = float(np.median(scores_by_pitch[pitch_index, start:end] /
                                    np.maximum(frame_max[start:end], 1e-8)))
            notes.append({
                "pitch": midi, "name": note_name(midi),
                "start_seconds": round(start * HOP_SIZE / SAMPLE_RATE, 4),
                "end_seconds": round(end * HOP_SIZE / SAMPLE_RATE, 4),
                "relative_strength": round(min(1.0, level), 3), "estimated": True,
                "velocity": max(1, min(127, round(45 + 70 * min(level, 1)))),
            })
    notes.sort(key=lambda item: (item["start_seconds"], item["pitch"]))
    if len(notes) > len(frame_rms) * max_polyphony:
        return notes, frame_rms, timbre
    return notes, frame_rms, timbre


def encode_vlq(value):
    if value < 0:
        raise ValueError("MIDI delta time cannot be negative")
    buffer = [value & 0x7F]
    value >>= 7
    while value:
        buffer.insert(0, 0x80 | (value & 0x7F))
        value >>= 7
    return bytes(buffer)


def midi_track(notes, tempo, title, channel=0):
    encoded_title = title.encode("utf-8")
    events = [(0, -2, b"\xff\x03" + encode_vlq(len(encoded_title)) + encoded_title)]
    for note in notes:
        start = round(note["start_seconds"] * tempo * 480 / 60)
        end = max(start + 1, round(note["end_seconds"] * tempo * 480 / 60))
        pitch = note["pitch"]
        velocity = note.get("velocity", 80)
        events.append((start, 1, bytes([0x90 | channel, pitch, velocity])))
        events.append((end, 0, bytes([0x80 | channel, pitch, 0])))
    events.sort(key=lambda event: (event[0], event[1]))
    body = bytearray()
    tick = 0
    for position, _, data in events:
        body += encode_vlq(position - tick) + data
        tick = position
    body += b"\x00\xff\x2f\x00"
    return b"MTrk" + len(body).to_bytes(4, "big") + body


def midi_bytes(tracks, tempo):
    header_track = bytearray(b"\x00\xff\x51\x03" + round(60_000_000 / tempo).to_bytes(3, "big"))
    header_track += b"\x00\xff\x2f\x00"
    track_data = [b"MTrk" + len(header_track).to_bytes(4, "big") + header_track]
    for title, notes, channel in tracks:
        track_data.append(midi_track(notes, tempo, title, channel))
    header = b"MThd\x00\x00\x00\x06" + (1).to_bytes(2, "big") + len(track_data).to_bytes(2, "big") + (480).to_bytes(2, "big")
    return header + b"".join(track_data)


def write_midi(path, tracks, tempo):
    Path(path).write_bytes(midi_bytes(tracks, tempo))


def decode_for_compare(path):
    return decode_mono(path).astype("float64")


def compare_mix(original, stems):
    np = prepare_numpy()
    source = decode_for_compare(original)
    parts = [decode_for_compare(item["path"]) for item in stems]
    length = min([len(source), *(len(part) for part in parts)])
    if length == 0:
        return {"duration_seconds": 0, "correlation": None, "residual_db": None}
    source = source[:length]
    combined = np.sum([part[:length] for part in parts], axis=0)
    denominator = float(np.dot(combined, combined))
    if denominator < 1e-12:
        return {"duration_seconds": round(length / SAMPLE_RATE, 3),
                "correlation": None, "residual_db": None}
    gain = float(np.dot(source, combined) / denominator)
    residual = source - combined * gain
    source_energy = float(np.dot(source, source))
    corr = float(np.dot(source, combined) /
                 max(math.sqrt(source_energy * denominator), 1e-12))
    ratio = float(np.dot(residual, residual) / max(source_energy, 1e-12))
    residual_db = -120.0 if ratio < 1e-12 else 10 * math.log10(ratio)
    return {
        "duration_seconds": round(length / SAMPLE_RATE, 3),
        "correlation": round(corr, 5),
        "residual_db_after_gain_fit": round(residual_db, 2),
        "fitted_gain": round(gain, 5),
        "note": "信号对照指标只供定位串音、错位或幅度差，不是扒谱准确率。",
    }


def chord_candidate(notes):
    pitch_class_weight = Counter()
    for note in notes:
        duration = max(0.01, note["end_seconds"] - note["start_seconds"])
        pitch_class_weight[note["pitch"] % 12] += (
            duration * note.get("relative_strength", 0.5)
        )
    if len(pitch_class_weight) < 3:
        return None
    templates = {
        "maj": (0, 4, 7), "min": (0, 3, 7), "dim": (0, 3, 6),
        "aug": (0, 4, 8), "sus2": (0, 2, 7), "sus4": (0, 5, 7),
        "7": (0, 4, 7, 10), "maj7": (0, 4, 7, 11),
        "min7": (0, 3, 7, 10),
    }
    total = sum(pitch_class_weight.values())
    best = None
    for root in range(12):
        for quality, intervals in templates.items():
            covered = sum(
                pitch_class_weight[(root + interval) % 12] for interval in intervals
            )
            support = covered / max(total, 1e-9)
            candidate = (support, root, quality, len(intervals))
            if best is None or candidate[0] > best[0]:
                best = candidate
    if best is None or best[0] < 0.46:
        return None
    return {
        "name": f"{PITCH_NAMES[best[1]]}{best[2]}",
        "support": round(best[0], 3),
        "status": "和弦音级推测，需按原曲核对",
    }


def arrangement_sections(records, frame_series, duration, window_seconds=4.0):
    np = prepare_numpy()
    sections = []
    end = max(0.0, float(duration))
    for start in np.arange(0, end, window_seconds):
        stop = min(float(start) + window_seconds, end)
        active_tracks = []
        note_summary = {}
        pitch_notes = []
        levels = {}
        for index, record in enumerate(records):
            values = frame_series[index]
            first = max(0, round(float(start) * SAMPLE_RATE / HOP_SIZE))
            last = min(len(values), max(first + 1, round(stop * SAMPLE_RATE / HOP_SIZE)))
            if first >= len(values):
                level = 0.0
            else:
                level = float(np.sqrt(np.mean(values[first:last] ** 2)))
            level_db = 20 * math.log10(max(level, 1e-9))
            levels[record["name"]] = round(level_db, 1)
            voice_notes = [
                note for note in record["notes"]
                if note["start_seconds"] < stop and note["end_seconds"] > start
            ]
            note_summary[record["name"]] = len(voice_notes)
            peak_db = record["rms_dbfs"]
            if level_db > max(-65, peak_db - 38):
                active_tracks.append(record["name"])
            if record["name"].lower() != "drums":
                pitch_notes.extend(voice_notes)
        sections.append({
            "start_seconds": round(float(start), 3),
            "end_seconds": round(stop, 3),
            "active_tracks": active_tracks,
            "track_levels_dbfs": levels,
            "note_events_per_track": note_summary,
            "pitch_classes": [
                PITCH_NAMES[index] for index, _ in Counter(
                    note["pitch"] % 12 for note in pitch_notes
                ).most_common(8)
            ],
            "chord_candidate": chord_candidate(pitch_notes),
        })
    return {
        "section_window_seconds": window_seconds,
        "sections": sections,
        "limits": [
            "四秒窗口只标记声部活动和变化位置，不代表自动识别了段落名称。",
            "和弦为音高候选推测，其他乐器可能仍混在 Other 分轨内。",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--original", type=Path,
                        help="覆盖 manifest 内的参考原曲，仅用于本次对照")
    args = parser.parse_args()
    staging = None
    try:
        np = prepare_numpy()
        manifest_path = args.manifest.expanduser().resolve()
        manifest = json.loads(manifest_path.read_text())
        if (not isinstance(manifest, dict)
                or manifest.get("schema_version") != 1
                or not isinstance(manifest.get("stems"), list)
                or not manifest["stems"]):
            raise ValueError("分轨清单格式错误或没有音频轨。")
        if not all(isinstance(item, dict) for item in manifest["stems"]):
            raise ValueError("分轨清单中包含无效的轨道记录。")
        original_override = args.original.expanduser().resolve() if args.original else None
        if original_override and not original_override.is_file():
            raise ValueError(f"指定的原曲文件不存在：{original_override}")
        output = args.out.expanduser().resolve()
        if output.exists():
            raise ValueError(f"输出目录已存在，为保护旧结果不会覆盖：{output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
        records = []
        midi_tracks = []
        all_rms = []
        all_track_frames = []
        notes_dir = staging / "midi"
        tracks_dir = staging / "tracks"
        notes_dir.mkdir(parents=True)
        tracks_dir.mkdir()
        for index, entry in enumerate(manifest["stems"]):
            path = Path(entry["path"]).expanduser()
            if not path.is_absolute():
                path = manifest_path.parent / path
            data = decode_mono(path)
            requested_name = entry.get("name")
            if not isinstance(requested_name, str) or not requested_name.strip():
                requested_name = Path(path).stem
            name = re.sub(r"[^A-Za-z0-9_.-]+", "_", requested_name)
            name = name.strip("._-") or f"stem-{index + 1}"
            if name in {item["name"] for item in records}:
                name = f"{name}-{index + 1}"
            duration = probe_duration(path)
            peak = float(np.max(np.abs(data)))
            overall_rms = float(np.sqrt(np.mean(data.astype(np.float64) ** 2)))
            dbfs = 20 * math.log10(max(overall_rms, 1e-9))
            kind = name.lower()
            notes, rms_frames, timbre = note_candidates(data, kind)
            bpm = estimate_bpm(rms_frames)
            all_rms.append(rms_frames)
            all_track_frames.append(rms_frames)
            record = {
                "name": name, "path": str(path), "duration_seconds": round(duration, 3),
                "sample_rate_hz": SAMPLE_RATE, "rms_dbfs": round(dbfs, 2),
                "peak_dbfs": round(20 * math.log10(max(peak, 1e-9)), 2),
                **timbre,
                "tempo_candidate_bpm": bpm, "tempo_requires_review": True,
                "note_count": len(notes),
                "notes": notes,
                "estimated_sections": [
                    {"start_seconds": note["start_seconds"], "end_seconds": note["end_seconds"],
                     "pitch": note["name"], "relative_strength": note["relative_strength"]}
                    for note in notes if note["relative_strength"] < 0.38
                ],
            }
            records.append(record)
            (tracks_dir / f"{index:02d}-{name}.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n"
            )
            channel = 9 if kind == "drums" else (index if index < 9 else index + 1) % 16
            write_midi(notes_dir / f"{index:02d}-{name}.mid", [(name, notes, channel)], bpm)
            midi_tracks.append((name, notes, channel))
        combined_rms = np.mean(np.stack(all_rms), axis=0) if all_rms else np.zeros(0)
        bpm = estimate_bpm(combined_rms)
        tempo_alternatives = [
            round(candidate, 2) for candidate in (bpm / 2, bpm * 2)
            if 40 <= candidate <= 240
        ]
        write_midi(notes_dir / "full.mid", midi_tracks, bpm)
        reference = original_override
        source_entry = manifest.get("source")
        if (reference is None and isinstance(source_entry, dict)
                and source_entry.get("path")):
            reference = Path(source_entry["path"]).expanduser()
            if not reference.is_absolute():
                reference = manifest_path.parent / reference
        comparison = None
        if reference and reference.is_file():
            comparison = compare_mix(reference, manifest["stems"])
        result = {
            "schema_version": 1, "manifest": str(manifest_path),
            "tempo_candidate_bpm": bpm, "tempo_alternatives_bpm": tempo_alternatives,
            "tempo_requires_review": True,
            "tracks": records, "mix_comparison": comparison,
        }
        max_duration = max(record["duration_seconds"] for record in records)
        arrangement = arrangement_sections(records, all_track_frames, max_duration)
        (staging / "arrangement.json").write_text(
            json.dumps(arrangement, ensure_ascii=False, indent=2) + "\n"
        )
        (staging / "analysis.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        report = [
            "# 分轨与音符分析",
            "",
            f"- 工具：{manifest.get('backend', 'unknown')} "
            f"（模型：{manifest.get('model', '不适用')}）",
            f"- 初步速度候选：{bpm} BPM"
            + (f"，半速或双倍速度候选为 {', '.join(map(str, tempo_alternatives))} BPM。"
               if tempo_alternatives else "。")
            + "须按原曲强拍核对。",
            f"- 声部数：{len(records)}。每个 MIDI 文件均保留输入音频的全曲时间。",
            "",
            "## 声部结果",
        ]
        for index, record in enumerate(records):
            guessed = [
                note for note in record["notes"]
                if note["relative_strength"] < 0.38
            ]
            common_pitches = ", ".join(
                name for name, _ in Counter(
                    note["name"] for note in record["notes"]
                ).most_common(12)
            ) or "未检测到"
            report.extend([
                f"### {record['name']}",
                f"- 时长 {record['duration_seconds']} 秒，响度 {record['rms_dbfs']} dBFS，"
                f"估计音符 {record['note_count']} 个。",
                f"- 音色参考：频谱重心 {record['spectral_centroid_hz']} Hz，"
                f"85% 频谱滚降 {record['spectral_rolloff_85_hz']} Hz。",
                f"- 音高候选：{common_pitches}。",
                "- 所有自动提取的 MIDI 音符都是候选估算，不是已确认的定谱。",
            ])
            if guessed:
                spans = "，".join(
                    f"{item['start_seconds']:.2f}–{item['end_seconds']:.2f} 秒 {item['pitch']} "
                    f"(相对强度 {item['relative_strength']})"
                    for item in guessed[:24]
                )
                report.append(
                    f"- 共有 {len(guessed)} 个相对信号较弱的音符，需优先核对。"
                    f"前 {min(24, len(guessed))} 个位置为：{spans}。"
                    "完整候选写在 MIDI 和 JSON。"
                )
            else:
                report.append("- 没有检测到明显偏弱的位置。机器候选仍需要结合原曲回听确认。")
            report.append(
                f"- MIDI 文件见 midi/{index:02d}-{record['name']}.mid。"
                f"事件数据见 tracks/{index:02d}-{record['name']}.json。"
            )
        if comparison:
            report.extend([
                "", "## 与原曲对照",
                f"- 原曲与分轨叠加的相关系数为 {comparison['correlation']}，拟合后余差为 "
                f"{comparison['residual_db_after_gain_fit']} dB。该数字不代表听写准确率。",
                "- 请回听原曲、单独分轨和重新叠加的分轨，检查串音、漏音、时间偏移与分离失真。",
            ])
        else:
            report.extend([
                "", "## 与原曲对照",
                (f"- 清单记录的原曲不存在：{reference}。本次未能计算分轨叠加指标。"
                 if reference else "- 未提供原曲，跳过分轨叠加对照。可用 --original 指定原曲后重跑。"),
                "- 当前报告不能据此判断串音或分离失真；请提供原曲并回听各条分轨。",
            ])
        report.extend([
            "", "## 声部编排窗口",
            f"- arrangement.json 按四秒汇总各轨响度、音符数、同时活动的声部和推测和弦，"
            f"可用于定位全曲变化。共 {len(arrangement['sections'])} 个窗口。",
            "- 四秒窗口不是段落标签。Other 内的多个乐器还需依靠回听和其他素材识别。",
        ])
        report.extend([
            "", "## 使用范围",
            "- FFT 音高检测用于生成可编辑的初稿。多音叠在一起时，泛音可能被识别成新音。",
            "- 所有音符均记录为机器候选。相对强度低于 0.38 的时间位置另列为优先复核段落。",
        ])
        (staging / "report.md").write_text("\n".join(report) + "\n")
        if output.exists():
            raise ValueError(f"分析期间输出目录已创建，为保护现有内容不会覆盖：{output}")
        staging.rename(output)
        staging = None
        print(json.dumps({"output": str(output), "tracks": len(records),
                          "midi_files": len(records) + 1, "tempo_candidate_bpm": bpm,
                          "tempo_alternatives_bpm": tempo_alternatives},
                         ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError,
            json.JSONDecodeError) as error:
        if staging and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        parser.exit(2, f"错误：{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
