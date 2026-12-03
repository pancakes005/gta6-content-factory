"""Regression tests for the Windows 11 failures:

1. cp1252 console/pipes: status symbols must never crash logging or CLI output.
2. Offline voice without espeak-ng: explicit, configurable, never reported as a voiceover.
3. Silent/near-silent voice audio: clear error at the voice step instead of
   "Could not determine duration of voice_trim.wav"; the test fixture's stand-in voice
   is audible.
Also: UTF-8 for files FFmpeg reads and for decoding FFmpeg/ffprobe output.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402
from src import voice_generator as vg  # noqa: E402
from src.utils import FactoryError, console_text, ffprobe_json, media_duration  # noqa: E402


def run_py(code: str, encoding: str = "cp1252") -> subprocess.CompletedProcess:
    """Run Python with Windows-like piped streams (PYTHONIOENCODING=cp1252)."""
    env = dict(os.environ, PYTHONIOENCODING=encoding)
    env.pop("PYTHONUTF8", None)
    return subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True)


class ConsoleEncodingTests(unittest.TestCase):
    def test_console_text_ascii_fallback_for_cp1252(self):
        s = "━━ TEST batch ✓ done ✗ failed ⚠ warn • a → b “q”"
        out = console_text(s, "cp1252")
        out.encode("cp1252")                       # must not raise
        self.assertIn("OK done", out)
        self.assertIn("X failed", out)
        self.assertTrue(out.startswith("== TEST"))
        self.assertEqual(console_text(s, "utf-8"), s)   # UTF-8 consoles keep the symbols

    def test_logging_and_print_with_cp1252_pipe(self):
        r = run_py("from src.utils import setup_logging, log\n"
                   "setup_logging(verbose=True)\n"
                   "log.info('[01/01] render ✓ ok ━━ ⚠ • ✗')\n"
                   "print('━━ TEST batch: 1/1 videos complete ━━  ✓')\n")
        err = r.stderr.decode("cp1252", "replace")
        self.assertEqual(r.returncode, 0, err)
        self.assertNotIn("Logging error", err)
        self.assertNotIn("UnicodeEncodeError", err)
        self.assertIn("render OK ok == ! * X", err + r.stdout.decode("cp1252"))
        self.assertIn("== TEST batch: 1/1 videos complete ==  OK", r.stdout.decode("cp1252"))

    def test_cli_check_with_cp1252_pipe(self):
        r = subprocess.run([sys.executable, "main.py", "--check"], cwd=REPO, capture_output=True,
                           env=dict(os.environ, PYTHONIOENCODING="cp1252"))
        err = r.stderr.decode("cp1252", "replace")
        self.assertNotIn("Traceback", err)
        self.assertNotIn("Logging error", err)
        self.assertIn("PRODUCTION", r.stdout.decode("cp1252"))


class Utf8FileAndProcessTests(unittest.TestCase):
    def test_concat_list_is_utf8_with_non_ascii_path(self):
        from src.video_editor import _write_concat_list

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "Andrei's PC ș" / "C:"
            d.mkdir(parents=True)
            lst = d / "shots.txt"
            _write_concat_list([d / "shot_000.mp4"], lst)
            text = lst.read_bytes().decode("utf-8")       # must be valid UTF-8
            self.assertIn("ș", text)
            self.assertIn("Andrei'\\''s PC", text)

    def test_ffprobe_on_non_ascii_windows_like_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "C:" / "Users" / "Andrei's PC ș"
            d.mkdir(parents=True)
            f = d / "clip ș.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x64:d=1", str(f)], check=True)
            self.assertAlmostEqual(media_duration(f), 1.0, delta=0.1)
            self.assertIn("ș", ffprobe_json(f)["format"]["filename"])


class SilentVoiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _audio(self, name: str, expr: str) -> Path:
        out = self.dir / name
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", expr, "-t", "5", "-ac", "1", str(out)],
                       check=True)
        return out

    def test_near_silent_voice_fails_clearly_at_voice_step(self):
        quiet = self._audio("quiet.mp3", "anoisesrc=d=5:a=0.002")          # ~ -55 dBFS
        with self.assertRaises(FactoryError) as ctx:
            vg._trim(quiet, self.dir / "voice_trim.wav", "elevenlabs")
        self.assertIn("no audible speech", str(ctx.exception))
        self.assertIn("dBFS", str(ctx.exception))

    def test_header_only_wav_has_explicit_error(self):
        quiet = self._audio("quiet2.wav", "anoisesrc=d=5:a=0.002")
        empty = self.dir / "empty.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(quiet), "-af",
                        "silenceremove=start_periods=1:start_threshold=-45dB", str(empty)], check=True)
        with self.assertRaises(FactoryError) as ctx:
            media_duration(empty)
        self.assertIn("no decodable audio", str(ctx.exception))

    def test_normal_voice_still_trims(self):
        loud = self._audio("loud.wav", "anoisesrc=d=5:a=0.5")
        self.assertAlmostEqual(vg._trim(loud, self.dir / "t.wav", "elevenlabs"), 5.0, delta=0.2)

    def test_fixture_stand_in_voice_is_audible_without_espeak(self):
        from tests.fixtures.stubs import make_voice_mp3

        mp3 = make_voice_mp3(self.dir / "v.mp3", seconds=10, force_fallback=True)
        mean, peak = vg.audio_levels(mp3)
        self.assertGreater(peak, -20.0)
        self.assertGreater(vg._trim(mp3, self.dir / "vt.wav", "elevenlabs"), 9.0)


class OfflineVoiceModeTests(unittest.TestCase):
    TEXT = "Okay, but hear me out. This is a short test line for the offline voice."

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_silent_mode_is_flagged_as_silent(self):
        with mock.patch.object(config, "OFFLINE_VOICE", "silent"):
            res = vg.generate_voice(self.TEXT, self.dir, mock=True)
        self.assertEqual(res["engine"], "silent")
        self.assertIsNone(res["voice_id"])

    def test_auto_without_espeak_falls_back_to_flagged_silent(self):
        with mock.patch.object(config, "OFFLINE_VOICE", "auto"), mock.patch.object(vg, "find_espeak", return_value=None), \
                mock.patch.object(vg, "piper_problem", return_value="Piper not set up (test)"):
            with self.assertLogs("factory", level="WARNING") as logs:
                vg._SILENT_WARNED = False
                res = vg.generate_voice(self.TEXT, self.dir, mock=True)
        self.assertEqual(res["engine"], "silent")
        self.assertTrue(any("NO SPEECH ENGINE" in m for m in logs.output))

    def test_espeak_mode_requires_espeak(self):
        with mock.patch.object(config, "OFFLINE_VOICE", "espeak"), mock.patch.object(vg, "find_espeak", return_value=None):
            with self.assertRaises(FactoryError) as ctx:
                vg.generate_voice(self.TEXT, self.dir, mock=True)
        self.assertIn("espeak-ng was not found", str(ctx.exception))

    def test_invalid_mode_rejected(self):
        with mock.patch.object(config, "OFFLINE_VOICE", "robot"):
            with self.assertRaises(FactoryError):
                vg.generate_voice(self.TEXT, self.dir, mock=True)


class SourceFolderMatchingTests(unittest.TestCase):
    """Found on the real Windows runner: an absolute source folder written differently from the
    resolved file path (8.3 short name such as C:\\Users\\RUNNER~1, or letter case) never matched,
    so an approved file was reported as "no rights record"."""

    def _rights(self, folder: str, clip: Path):
        from src.asset_registry import Registry

        data = {"version": 1, "assets": {},
                "sources": {"t": {"name": "t", "kinds": ["gameplay"], "folders": [folder], "status": "approved",
                                  "commercial_use": True, "monetization": True}}}
        reg = Registry(data, Path(tempfile.gettempdir()) / "unused_sources.json")
        return reg.rights(clip, "gameplay")

    def _clip(self, d: Path) -> Path:
        clip = d / "night_city_drive.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:d=1:r=10", str(clip)],
                       check=True)
        return clip

    def test_alias_of_absolute_folder_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir()
            alias = Path(tmp) / "ALIAS~1"
            try:
                os.symlink(real, alias, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"cannot create a directory symlink here: {exc}")
            r = self._rights(str(alias), self._clip(real))
            self.assertTrue(r.production_ok, r.reasons)
            self.assertEqual(r.source_id, "t")

    @unittest.skipUnless(os.name == "nt", "Windows paths are case-insensitive")
    def test_folder_letter_case_ignored_on_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self._rights(str(Path(tmp)).upper(), self._clip(Path(tmp)))
            self.assertTrue(r.production_ok, r.reasons)


if __name__ == "__main__":
    unittest.main()
