#!/usr/bin/env python3
"""Discover local stem splitters, separate audio offline, or import existing stems."""
import argparse
import json
import math
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

AUDIO_SUFFIXES = {".wav", ".flac", ".mp3", ".m4a", ".aif", ".aiff", ".ogg"}
HOSTS = (
    ("Ableton Live", "Ableton Live 12 Suite.app", "Live", "12.3.5"),
    ("Logic Pro", "Logic Pro.app", "com.apple.logic10", "11.1.1"),
    ("FL Studio", "FL Studio 20.app", "com.image-line.flstudio", "20.8.4.2072"),
    ("RipX", "RipX.app", None, "6.0.2"),
    ("iZotope RX", "iZotope RX 11 Audio Editor.app", None, "11.2.0.4231"),
)


def run_checked(command, timeout=20, env=None):
    return subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=timeout, env=env
    )


def make_staging_dir(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))


def publish_staging_dir(staging, output):
    if output.exists():
        raise ValueError(f"输出目录已创建，为保护现有内容不会覆盖：{output}")
    staging.rename(output)


def probe_audio(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"音频文件不存在：{path}")
    if path.suffix.lower() not in AUDIO_SUFFIXES:
        raise ValueError(f"不支持的音频格式：{path.suffix}")
    result = run_checked([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=sample_rate,channels:format=duration",
        "-of", "json", str(path),
    ])
    if result.returncode:
        raise ValueError(f"FFprobe 无法读取音频：{result.stderr.strip()}")
    info = json.loads(result.stdout)
    if not info.get("streams") or not info.get("format", {}).get("duration"):
        raise ValueError(f"音频没有有效声音内容：{path}")
    duration = float(info["format"]["duration"])
    sample_rate = int(info["streams"][0].get("sample_rate", 0))
    channels = int(info["streams"][0].get("channels", 0))
    if not math.isfinite(duration) or duration <= 0 or sample_rate <= 0 or channels <= 0:
        raise ValueError(f"音频时长、采样率或声道数无效：{path}")
    return {
        "path": str(path),
        "duration_seconds": duration,
        "sample_rate": sample_rate,
        "channels": channels,
    }


def demucs_candidates():
    candidates = []
    override = os.environ.get("SONG_RECONSTRUCTION_DEMUCS")
    if override:
        expanded = Path(override).expanduser()
        found = shutil.which(override)
        candidates.append(Path(found) if found else expanded)
    found = shutil.which("demucs")
    if found:
        candidates.append(Path(found))
    roots = [
        Path.home() / ".cache/uv/environments-v2",
        Path.home() / ".cache/uv/archive-v0",
        Path.home() / ".local/pipx/venvs",
        Path.home() / ".venvs",
        Path.home() / ".virtualenvs",
    ]
    for root in roots:
        if root.is_dir():
            candidates.extend(root.glob("*/bin/demucs"))
            candidates.extend(root.glob("*/*/bin/demucs"))
    seen = set()
    for path in candidates:
        resolved = path.resolve()
        if str(resolved) in seen or not resolved.is_file():
            continue
        seen.add(str(resolved))
        yield path if os.access(path, os.X_OK) else resolved


def model_path(executable):
    configured = os.environ.get("SONG_RECONSTRUCTION_DEMUCS_MODEL_DIR")
    roots = [Path(configured).expanduser()] if configured else []
    roots.extend([
        Path.home() / ".cache/torch/hub/checkpoints",
        Path.home() / ".cache/torch/checkpoints",
    ])
    executable_path = Path(executable).resolve()
    package = executable_path.parent.parent / "lib/python3.12/site-packages/demucs"
    if package.is_dir():
        roots.append(Path.home() / ".cache/torch/hub/checkpoints")
    for root in roots:
        if not root.is_dir():
            continue
        models = sorted(root.glob("*.th"))
        for wanted in ("htdemucs", "955717e8"):
            match = next((item for item in models if item.stem.split("-")[0] == wanted), None)
            if match:
                return match
    return None


def installed_apps():
    apps = []
    roots = [Path("/Applications"), Path.home() / "Applications"]
    installed = {entry.name: entry for root in roots if root.is_dir()
                 for entry in root.iterdir() if entry.is_dir() and entry.suffix == ".app"}
    for name, bundle, bundle_id, fallback in HOSTS:
        app = installed.get(bundle)
        if app is None:
            apps.append({"name": name, "status": "未安装", "automatic": False})
            continue
        version = fallback
        plist = app / "Contents/Info.plist"
        if plist.is_file():
            try:
                info = plistlib.loads(plist.read_bytes())
                version = info.get("CFBundleShortVersionString", version)
                if name == "FL Studio":
                    version = info.get("CFBundleVersion", version)
            except (OSError, plistlib.InvalidFileException):
                pass
        detail = {
            "name": name,
            "version": version,
            "status": "需人工通过软件界面分离或导出",
            "automatic": False,
        }
        if name == "Ableton Live":
            detail["separation"] = (
                "Live 12.3 Suite 及以上支持人声、鼓、Bass、Other 四轨。"
                if _version_at_least(version, (12, 3))
                else "当前版本早于 Live 12.3 Suite 的内置分轨。"
            )
        elif name == "Logic Pro":
            detail["separation"] = (
                "11.2 起增加独立吉他和钢琴分轨；当前安装版不支持这两类独立轨。"
                if _version_at_least(version, (11, 2))
                else "当前版本早于 Logic Pro 11.2 的独立吉他、钢琴分轨。"
            )
        elif name == "FL Studio":
            detail["separation"] = (
                "21.2 起内置 Extract Stems。"
                if _version_at_least(version, (21, 2))
                else "当前版本早于 21.2，未提供内置 Extract Stems。"
            )
        elif name == "RipX":
            detail["separation"] = "支持界面内分层，并可从界面导出音频层。"
        elif name == "iZotope RX":
            detail["separation"] = "可在界面中检查 Music Rebalance 分离与导出。"
        apps.append(detail)
    return apps


def _version_at_least(version, minimum):
    try:
        actual = tuple(int(part) for part in version.split(".")[:len(minimum)])
        return actual >= minimum
    except (ValueError, AttributeError):
        return False


def inventory():
    result = {
        "backends": [],
        "apps": installed_apps(),
        "offline_only": True,
        "network_access": False,
    }
    for executable in demucs_candidates():
        model = model_path(executable)
        result["backends"].append({
            "name": "demucs",
            "status": "可离线调用" if model else "已安装，本地 HTDemucs 模型未找到",
            "automatic": model is not None,
            "executable": str(executable),
            "model": str(model) if model else None,
        })
    for name in ("UVR_CLI", "audio-separator"):
        executable = shutil.which(name)
        if executable:
            result["backends"].append({
                "name": name.lower(),
                "status": "命令行入口可用，需核实本地模型后才能分轨",
                "automatic": False,
                "executable": executable,
            })
    if not result["backends"]:
        result["backends"].append({
            "name": "local",
            "status": "未发现可直接调用的本地 AI 分轨入口",
            "automatic": False,
        })
    return result


def import_stems(files, output):
    output = Path(output).expanduser().resolve()
    if output.exists():
        raise ValueError(f"输出目录已存在，为保护旧结果不会覆盖：{output}")
    if not files:
        raise ValueError("请提供至少一个已有分轨音频。")
    sources = [probe_audio(item) for item in files]
    original_durations = [item["duration_seconds"] for item in sources]
    if max(original_durations) - min(original_durations) > 0.1:
        raise ValueError("导入的分轨时长相差超过 0.1 秒，先校正它们的起点和时长。")
    stems = []
    used = set()
    for item in sources:
        source = Path(item["path"])
        name = source.stem.lower()
        for label in ("vocals", "vocal", "voice", "drums", "drum", "bass",
                      "other", "guitar", "piano", "instrument", "keys"):
            if label in name:
                name = label
                break
        if name in used:
            name = f"{name}-{len(used) + 1}"
        used.add(name)
        stems.append({"name": name, **item})
    staging = make_staging_dir(output)
    try:
        payload = {
            "schema_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "backend": "existing",
            "source": None,
            "stems": stems,
        }
        (staging / "manifest.json").write_text(json.dumps(payload, indent=2) + "\n")
        publish_staging_dir(staging, output)
        return payload
    except (OSError, ValueError):
        shutil.rmtree(staging, ignore_errors=True)
        raise


def separate(source, output, backend="auto", timeout=7200):
    source_info = probe_audio(source)
    output = Path(output).expanduser().resolve()
    if output.exists():
        raise ValueError(f"输出目录已存在，为保护旧结果不会覆盖：{output}")
    discovered = inventory()
    available = next((item for item in discovered["backends"]
                      if item["name"] == "demucs" and item["automatic"]), None)
    if backend not in ("auto", "demucs"):
        raise ValueError(f"未验证可自动调用后端：{backend}")
    if available is None:
        raise RuntimeError(
            "未找到可离线调用的分轨程序与本地模型。桌面软件尚未接通脚本自动调用；"
            "请先用 --list-tools 核对当前版本和分离功能，在独立工程中导出分轨，"
            "再使用 --existing 导入。"
        )
    executable = available["executable"]
    model = available["model"]
    model_name = Path(model).stem.split("-")[0]
    validated = []
    with tempfile.TemporaryDirectory(prefix="song-stems-") as work_dir:
        work = Path(work_dir)
        env = os.environ.copy()
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        command = [
            executable, "--repo", str(Path(model).parent), "-n", model_name,
            "--float32", "--out", str(work), str(Path(source_info["path"])),
        ]
        attempts = []
        result = run_checked(command, timeout=timeout, env=env)
        attempts.append({"device": "automatic", "returncode": result.returncode})
        if result.returncode and sys.platform == "darwin":
            retry = command.copy()
            retry[1:1] = ["-d", "cpu"]
            result = run_checked(retry, timeout=timeout, env=env)
            attempts.append({"device": "cpu", "returncode": result.returncode})
        if result.returncode:
            error = (result.stderr or result.stdout)[-3000:]
            raise RuntimeError(f"Demucs 分离失败。诊断：{error}")
        produced = sorted(work.rglob("*.wav"))
        expected = ("drums", "bass", "other", "vocals")
        by_name = {path.stem.lower(): path for path in produced}
        missing = [name for name in expected if name not in by_name]
        if missing:
            raise RuntimeError(f"Demucs 未生成完整四轨，缺少：{', '.join(missing)}")
        for name in expected:
            generated = by_name[name]
            info = probe_audio(generated)
            if abs(info["duration_seconds"] - source_info["duration_seconds"]) > 0.15:
                raise RuntimeError(f"{name} 分轨时长与原曲不符，结果已丢弃。")
            validated.append((name, generated, info))
        staging = make_staging_dir(output)
        try:
            stem_dir = staging / "stems"
            stem_dir.mkdir()
            stems = []
            for name, generated, info in validated:
                destination = stem_dir / f"{name}.wav"
                shutil.copy2(generated, destination)
                final_path = output / "stems" / f"{name}.wav"
                stems.append({"name": name, **info, "path": str(final_path)})
            payload = {
                "schema_version": 1,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "backend": "demucs",
                "model": model_name,
                "attempts": attempts,
                "source": source_info,
                "stems": stems,
            }
            (staging / "manifest.json").write_text(
                json.dumps(payload, indent=2) + "\n"
            )
            publish_staging_dir(staging, output)
        except (OSError, ValueError):
            shutil.rmtree(staging, ignore_errors=True)
            raise
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--backend", choices=("auto", "demucs"), default="auto")
    parser.add_argument("--existing", nargs="+", type=Path,
                        help="直接导入已存在的分轨音频")
    parser.add_argument("--timeout", type=int, default=7200)
    parser.add_argument("--list-tools", action="store_true")
    args = parser.parse_args()
    try:
        if args.list_tools:
            print(json.dumps(inventory(), ensure_ascii=False, indent=2))
            return 0
        if not args.out:
            parser.error("分轨或导入时必须提供 --out")
        result = (import_stems(args.existing, args.out) if args.existing else
                  separate(args.input, args.out, args.backend, args.timeout))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"错误：{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
