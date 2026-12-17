import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stems = load_script("stems")
analysis = load_script("music_analysis")
np = analysis.prepare_numpy()


def make_sine(path, seconds=1, frequency=440):
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi",
        "-i", f"sine=frequency={frequency}:duration={seconds}",
        "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(path),
    ], check=True, capture_output=True)


class StemWorkflowTests(unittest.TestCase):
    def test_inventory_reports_desktop_apps_as_manual(self):
        result = stems.inventory()
        self.assertFalse(result["network_access"])
        for app in result["apps"]:
            if app["status"] != "未安装":
                self.assertFalse(app["automatic"])

    def test_import_existing_aligned_stems_without_copy_or_overwrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            vocals = root / "vocals.wav"
            drums = root / "drums.wav"
            make_sine(vocals)
            make_sine(drums, frequency=120)
            output = root / "result"
            manifest = stems.import_stems([vocals, drums], output)
            self.assertEqual([item["name"] for item in manifest["stems"]],
                             ["vocals", "drums"])
            self.assertEqual(json.loads((output / "manifest.json").read_text())["backend"],
                             "existing")
            self.assertEqual(Path(manifest["stems"][0]["path"]), vocals.resolve())
            with self.assertRaises(ValueError):
                stems.import_stems([vocals], output)

    def test_import_rejects_misaligned_stems(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "vocals.wav"
            second = root / "bass.wav"
            make_sine(first, seconds=1)
            make_sine(second, seconds=2, frequency=100)
            with self.assertRaisesRegex(ValueError, "时长相差"):
                stems.import_stems([first, second], root / "result")
            self.assertFalse((root / "result").exists())

    def test_offline_separation_reports_missing_model_without_touching_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.wav"
            make_sine(source)
            with patch.object(stems, "inventory", return_value={"backends": []}):
                with self.assertRaisesRegex(RuntimeError, "本地模型"):
                    stems.separate(source, root / "result")
            self.assertFalse((root / "result").exists())

    def test_missing_backend_does_not_claim_unverified_desktop_apps_are_usable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.wav"
            make_sine(source)
            inventory = {
                "backends": [],
                "apps": [{
                    "name": "FL Studio",
                    "version": "20.8.4.2072",
                    "status": "需人工通过软件界面分离或导出",
                    "automatic": False,
                    "separation": "当前版本早于 21.2，未提供内置 Extract Stems。",
                }],
            }
            with patch.object(stems, "inventory", return_value=inventory):
                with self.assertRaisesRegex(RuntimeError, "--list-tools") as error:
                    stems.separate(source, root / "result")
            self.assertNotIn("FL Studio", str(error.exception))

    def test_note_detector_finds_single_tone_and_emits_valid_multitrack_midi(self):
        t = np.arange(SAMPLE_COUNT := 22050 * 2, dtype=np.float32) / 22050
        tone = np.sin(2 * np.pi * 440 * t) * np.linspace(0.8, 0.3, SAMPLE_COUNT)
        notes, _, timbre = analysis.note_candidates(tone, "vocals")
        self.assertTrue(any(item["name"] == "A4" for item in notes), notes[:8])
        self.assertGreater(timbre["spectral_centroid_hz"], 300)
        self.assertGreater(timbre["spectral_rolloff_85_hz"], 300)
        payload = analysis.midi_bytes([("vocal", notes, 0)], 120)
        self.assertEqual(payload[:4], b"MThd")
        self.assertEqual(int.from_bytes(payload[10:12], "big"), 2)
        position = 14
        chunks = []
        while position < len(payload):
            self.assertEqual(payload[position:position + 4], b"MTrk")
            length = int.from_bytes(payload[position + 4:position + 8], "big")
            chunks.append(payload[position + 8:position + 8 + length])
            position += 8 + length
        self.assertEqual(len(chunks), 2)
        self.assertEqual(position, len(payload))
        self.assertIn(b"\x90", chunks[1])
        self.assertIn(b"\x80", chunks[1])

    def test_analysis_cli_writes_report_and_separate_midi_tracks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "reference.wav"
            voice = root / "vocals.wav"
            bass = root / "bass.wav"
            make_sine(source, seconds=2, frequency=440)
            make_sine(voice, seconds=2, frequency=440)
            make_sine(bass, seconds=2, frequency=110)
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps({
                "schema_version": 1, "backend": "existing", "source": {
                    "path": str(source),
                }, "stems": [
                    {"name": name, "path": str(path)}
                    for name, path in (("vocals", voice), ("bass", bass))
                ],
            }))
            output = root / "analysis"
            command = [
                sys.executable, str(SCRIPTS / "music_analysis.py"),
                str(manifest_path), "--out", str(output),
            ]
            result = subprocess.run(
                command, capture_output=True, text=True, check=False,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(list((output / "midi").glob("*.mid"))), 3)
            self.assertTrue((output / "report.md").is_file())
            self.assertTrue((output / "arrangement.json").is_file())
            report = json.loads((output / "analysis.json").read_text())
            self.assertEqual(len(report["tracks"]), 2)
            self.assertIsNotNone(report["mix_comparison"]["correlation"])
            self.assertTrue(all(note["estimated"] for track in report["tracks"]
                                for note in track["notes"]))
            arrangement = json.loads((output / "arrangement.json").read_text())
            self.assertTrue(arrangement["sections"])

    def test_analysis_failure_removes_partial_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bad = root / "bad.wav"
            bad.write_text("not an audio file")
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "schema_version": 1, "stems": [
                    {"name": "voice", "path": str(bad)},
                ],
            }))
            output = root / "analysis"
            result = subprocess.run([
                sys.executable, str(SCRIPTS / "music_analysis.py"),
                str(manifest), "--out", str(output),
            ], capture_output=True, text=True, check=False, timeout=60)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(output.exists())
            self.assertEqual(list(root.glob(".analysis.*")), [])

    def test_existing_stems_report_missing_original_and_reject_bad_override(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            voice = root / "vocals.wav"
            make_sine(voice, seconds=2, frequency=440)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "schema_version": 1, "backend": "existing", "source": None,
                "stems": [{"name": "vocals", "path": str(voice)}],
            }))
            output = root / "analysis"
            command = [
                sys.executable, str(SCRIPTS / "music_analysis.py"),
                str(manifest), "--out", str(output),
            ]
            result = subprocess.run(
                command, capture_output=True, text=True, check=False,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((output / "analysis.json").read_text())
            self.assertIsNone(report["mix_comparison"])
            self.assertIn("未提供原曲", (output / "report.md").read_text())

            invalid_output = root / "invalid-analysis"
            result = subprocess.run([
                sys.executable, str(SCRIPTS / "music_analysis.py"),
                str(manifest), "--out", str(invalid_output),
                "--original", str(root / "missing-original.wav"),
            ], capture_output=True, text=True, check=False, timeout=60)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("原曲文件不存在", result.stderr)
            self.assertFalse(invalid_output.exists())


if __name__ == "__main__":
    unittest.main()
