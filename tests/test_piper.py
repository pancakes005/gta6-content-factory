"""Piper TTS integration: command construction, generation, missing model/config, fallback.

No model is downloaded and no API is called: a tiny FAKE `piper` package is put first on the
import path, so `sys.executable -m piper` (exactly what the factory runs) executes the fake.
It records its arguments and stdin and writes a speech-like 22.05 kHz WAV, like real Piper.
"""
from __future__ import annotations

import importlib
import json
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
from src.utils import FactoryError, media_duration  # noqa: E402

FAKE_PIPER = r'''
import argparse, json, math, os, random, sys, wave
p = argparse.ArgumentParser()
p.add_argument("-m", "--model"); p.add_argument("-s", "--speaker", type=int); p.add_argument("-f", "--output-file")
args, _ = p.parse_known_args()
text = sys.stdin.buffer.read().decode("utf-8")
if os.environ.get("FAKE_PIPER_LOG"):
    with open(os.environ["FAKE_PIPER_LOG"], "w", encoding="utf-8") as fh:
        json.dump({"argv": sys.argv[1:], "stdin": text, "executable": sys.executable}, fh)
if os.environ.get("FAKE_PIPER_FAIL"):
    sys.stderr.write("onnxruntime: fake failure boom\n"); sys.exit(3)
sr, secs = 22050, max(1.0, len(text.split()) / 2.6)
rnd, frames = random.Random(1), bytearray()
for i in range(int(sr * secs)):
    amp = 0.0 if os.environ.get("FAKE_PIPER_SILENT") else 0.35 * abs(math.sin(math.pi * 3 * i / sr))
    v = int(max(-1.0, min(1.0, rnd.uniform(-1, 1) * amp)) * 32767)
    frames += v.to_bytes(2, "little", signed=True)
with wave.open(args.output_file, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(bytes(frames))
'''

TEXT = "Okay, but hear me out. What if Jason is hiding something from Lucia? Nothing is confirmed yet."


class PiperBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        pkg = root / "fakepkg" / "piper"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "__main__.py").write_text(FAKE_PIPER, encoding="utf-8")
        self.model = root / "voices" / "en_US-test-medium.onnx"
        self.model.parent.mkdir()
        self.model.write_bytes(b"not a real onnx model")
        self.cfg = self.model.with_name(self.model.name + ".json")
        self.cfg.write_text(json.dumps({"num_speakers": 904, "audio": {"sample_rate": 22050}}), encoding="utf-8")
        self.log_file = root / "piper_call.json"
        self.work = root / "work ș"          # non-ASCII, with a space
        fake = str(root / "fakepkg")
        sys.path.insert(0, fake)
        importlib.invalidate_caches()
        self.addCleanup(lambda: sys.path.remove(fake))
        env = {"PYTHONPATH": os.pathsep.join(filter(None, [fake, os.environ.get("PYTHONPATH")])),
               "FAKE_PIPER_LOG": str(self.log_file)}
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.object(config, "PIPER_MODEL", str(self.model)),
                        mock.patch.object(config, "PIPER_SPEAKER", "0"),
                        mock.patch.object(config, "OFFLINE_VOICE", "auto"),
                        mock.patch.object(config, "has_elevenlabs_key", return_value=False)):
            patcher.start()
            self.addCleanup(patcher.stop)
        vg._SILENT_WARNED = False

    def tearDown(self):
        self.tmp.cleanup()

    def call(self) -> dict:
        return json.loads(self.log_file.read_text(encoding="utf-8"))


class PiperCommandTests(PiperBase):
    def test_command_uses_this_interpreter_model_and_speaker(self):
        cmd = vg.piper_command(Path("m.onnx"), 0, Path("out.wav"))
        self.assertEqual(cmd, [sys.executable, "-m", "piper", "-m", "m.onnx", "-s", "0", "-f", "out.wav"])

    def test_default_settings(self):
        with mock.patch.object(config, "PIPER_MODEL", "assets/voices/piper/en_US-libritts_r-medium.onnx"):
            model, cfg = vg.piper_files()
        self.assertEqual(model, config.ROOT / "assets" / "voices" / "piper" / "en_US-libritts_r-medium.onnx")
        self.assertEqual(cfg.name, "en_US-libritts_r-medium.onnx.json")
        self.assertEqual(cfg.parent, model.parent)

    def test_relative_windows_style_path_resolved_from_project_root(self):
        with mock.patch.object(config, "PIPER_MODEL", r"assets\voices\piper\x.onnx"):
            self.assertEqual(config.piper_model_path(), config.ROOT / "assets" / "voices" / "piper" / "x.onnx")

    def test_absolute_path_kept(self):
        self.assertEqual(vg.piper_files()[0], self.model)

    def test_speaker_validation(self):
        with mock.patch.object(config, "PIPER_SPEAKER", "abc"):
            self.assertIn("FACTORY_PIPER_SPEAKER", vg.piper_problem())
        with mock.patch.object(config, "PIPER_SPEAKER", "904"):
            self.assertIn("valid IDs 0-903", vg.piper_problem())
        self.assertIsNone(vg.piper_problem())


class PiperGenerationTests(PiperBase):
    def test_generates_48k_mono_voice_with_piper(self):
        res = vg.generate_voice(TEXT, self.work, mock=True)
        self.assertEqual(res["engine"], "piper")
        self.assertIsNone(res["voice_id"])
        out = Path(res["path"])
        self.assertEqual(out, self.work / "voice.wav")
        info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(out)],
                                         capture_output=True, text=True, check=True).stdout)["streams"][0]
        self.assertEqual((info["sample_rate"], info["channels"], info["codec_name"]), ("48000", 1, "pcm_s16le"))
        self.assertAlmostEqual(res["duration"], media_duration(out), delta=0.05)
        self.assertGreater(res["duration"], 3)
        self.assertEqual(sorted(p.name for p in self.work.iterdir()), ["voice.wav"])   # temp files removed

        call = self.call()
        self.assertEqual(Path(call["executable"]).resolve(), Path(sys.executable).resolve())
        argv = call["argv"]
        self.assertEqual(argv[argv.index("-m") + 1], str(self.model))
        self.assertEqual(argv[argv.index("-s") + 1], "0")
        self.assertEqual(Path(argv[argv.index("-f") + 1]), self.work / "voice_raw.wav")
        self.assertEqual(call["stdin"], " ".join(vg.prepare_tts_text(TEXT).split()))   # one line -> one WAV

    def test_engine_priority(self):
        with mock.patch.object(vg, "find_espeak", return_value="espeak-ng"):
            self.assertEqual([n for n, _, _ in vg.voice_engines(mock=True)], ["piper", "espeak-ng", "silent"])
            with mock.patch.object(config, "has_elevenlabs_key", return_value=True):
                # The production default remains local Piper even if an old API key exists.
                self.assertEqual([n for n, _, _ in vg.voice_engines(mock=False)], ["piper"])
                # mock runs never call the API, even with a key
                self.assertEqual([n for n, _, _ in vg.voice_engines(mock=True)][0], "piper")

    def test_elevenlabs_requires_explicit_paid_engine_opt_in(self):
        def fake_eleven(text, raw, speed=None):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=d=4:a=0.4", str(raw)],
                           check=True)
        with mock.patch.object(config, "VOICE_ENGINE", "elevenlabs"), \
                mock.patch.object(config, "has_elevenlabs_key", return_value=True), \
                mock.patch.object(vg, "_elevenlabs_tts", fake_eleven):
            res = vg.generate_voice(TEXT, self.work, mock=False)
        self.assertEqual(res["engine"], "elevenlabs")
        self.assertFalse(self.log_file.exists(), "Piper must not run when ElevenLabs is configured")


class PiperMissingTests(PiperBase):
    def test_explicit_piper_missing_model(self):
        self.model.unlink()
        with mock.patch.object(config, "OFFLINE_VOICE", "piper"):
            with self.assertRaises(FactoryError) as ctx:
                vg.generate_voice(TEXT, self.work, mock=True)
        self.assertIn("Piper model not found", str(ctx.exception))
        self.assertIn(str(self.model), str(ctx.exception))

    def test_explicit_piper_missing_config_json(self):
        self.cfg.unlink()
        with mock.patch.object(config, "OFFLINE_VOICE", "piper"):
            with self.assertRaises(FactoryError) as ctx:
                vg.generate_voice(TEXT, self.work, mock=True)
        self.assertIn(".onnx.json", str(ctx.exception))

    def test_explicit_piper_package_missing(self):
        with mock.patch.object(config, "OFFLINE_VOICE", "piper"), \
                mock.patch.object(vg, "_piper_module_available", return_value=False):
            with self.assertRaises(FactoryError) as ctx:
                vg.generate_voice(TEXT, self.work, mock=True)
        self.assertIn("Piper package is not installed", str(ctx.exception))

    def test_explicit_piper_runtime_failure_is_an_error(self):
        with mock.patch.object(config, "OFFLINE_VOICE", "piper"), mock.patch.dict(os.environ, {"FAKE_PIPER_FAIL": "1"}):
            with self.assertRaises(FactoryError) as ctx:
                vg.generate_voice(TEXT, self.work, mock=True)
        self.assertIn("Piper failed (exit 3)", str(ctx.exception))
        self.assertIn("fake failure boom", str(ctx.exception))

    def test_silent_piper_output_is_not_accepted_as_voiceover(self):
        with mock.patch.object(config, "OFFLINE_VOICE", "piper"), mock.patch.dict(os.environ, {"FAKE_PIPER_SILENT": "1"}):
            with self.assertRaises(FactoryError) as ctx:
                vg.generate_voice(TEXT, self.work, mock=True)
        self.assertIn("no audible speech", str(ctx.exception))


class PiperFallbackTests(PiperBase):
    def test_auto_missing_model_falls_back_to_espeak(self):
        self.model.unlink()
        with mock.patch.object(vg, "find_espeak", return_value="espeak-ng"):
            self.assertEqual([n for n, _, _ in vg.voice_engines(mock=True)], ["espeak-ng", "silent"])

    def test_auto_runtime_failure_falls_back_with_warning_and_flags_silence(self):
        with mock.patch.dict(os.environ, {"FAKE_PIPER_FAIL": "1"}), \
                mock.patch.object(vg, "find_espeak", return_value=None):
            with self.assertLogs("factory", level="WARNING") as logs:
                res = vg.generate_voice(TEXT, self.work, mock=True)
        self.assertEqual(res["engine"], "silent")        # recorded as NO voiceover downstream
        text = "\n".join(logs.output)
        self.assertIn("Piper failed, falling back", text)
        self.assertIn("NO SPEECH ENGINE", text)

    def test_silent_not_allowed_is_an_error(self):
        self.model.unlink()
        with mock.patch.object(vg, "find_espeak", return_value=None), \
                mock.patch.object(config, "ALLOW_SILENT_VOICE", False):
            with self.assertRaises(FactoryError):
                vg.generate_voice(TEXT, self.work, mock=True)

    def test_invalid_mode_lists_piper(self):
        with mock.patch.object(config, "OFFLINE_VOICE", "robot"):
            with self.assertRaises(FactoryError) as ctx:
                vg.voice_engines(mock=True)
        self.assertIn("piper", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
