"""Regression: "Whisper unavailable (open() got an unexpected keyword argument 'metadata_errors')".

faster-whisper (up to at least 1.2.1) decodes a file PATH with PyAV and passes
`metadata_errors="ignore"` to av.open(); newer PyAV releases removed that argument, so every
video silently fell back to estimated subtitle timing. The factory now decodes the voice with
FFmpeg and hands Whisper a 16 kHz float32 array, so PyAV is never used for decoding.
No Whisper model is downloaded: a fake model records what it receives.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import numpy as np  # noqa: E402

from src import subtitle_generator as sg  # noqa: E402

TEXT = "Okay but hear me out what if Jason is hiding something from Lucia"


class _Word:
    def __init__(self, word, start, end):
        self.word, self.start, self.end = word, start, end


class _Seg:
    def __init__(self, words):
        self.words = words


class FakeFasterWhisper:
    """Behaves like faster_whisper.WhisperModel.transcribe for a NumPy input; a path input
    fails exactly like faster-whisper + new PyAV did."""

    def __init__(self):
        self.received = None

    def transcribe(self, audio, **kw):
        self.received = audio
        if not isinstance(audio, np.ndarray):
            raise TypeError("open() got an unexpected keyword argument 'metadata_errors'")
        dur = len(audio) / 16000
        words = TEXT.split()
        step = dur / len(words)
        return [_Seg([_Word(" " + w, i * step, (i + 0.9) * step) for i, w in enumerate(words)])], None


class FakeOpenAIWhisper:
    def __init__(self):
        self.received = None

    def transcribe(self, audio, **kw):
        self.received = audio
        return {"segments": [{"words": [{"word": " Okay", "start": 0.0, "end": 0.3}]}]}


class WhisperAudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name) / "Andrei's PC ș"
        d.mkdir()
        self.voice = d / "voice.wav"            # what the pipeline produces: 48 kHz mono WAV
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=3",
                        "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(self.voice)], check=True)
        patcher = mock.patch.object(sg, "_WHISPER", None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ffmpeg_decodes_to_16k_mono_float32(self):
        samples = sg.load_audio_16k(self.voice)
        self.assertEqual(samples.dtype, np.float32)
        self.assertEqual(samples.ndim, 1)
        self.assertAlmostEqual(len(samples) / 16000, 3.0, delta=0.02)
        self.assertLessEqual(float(np.abs(samples).max()), 1.0)
        self.assertGreater(float(np.abs(samples).max()), 0.05)

    def test_faster_whisper_gets_samples_not_a_path(self):
        model = FakeFasterWhisper()
        with mock.patch.object(sg, "_WHISPER", ("faster", model)):
            words = sg.whisper_words(self.voice, TEXT)
        self.assertIsInstance(model.received, np.ndarray)
        self.assertEqual(len(words), len(TEXT.split()))
        self.assertEqual(words[0][0], "Okay")

    def test_openai_whisper_gets_samples_too(self):
        model = FakeOpenAIWhisper()
        with mock.patch.object(sg, "_WHISPER", ("openai", model)):
            sg.whisper_words(self.voice, TEXT)
        self.assertIsInstance(model.received, np.ndarray)
        self.assertEqual(model.received.dtype, np.float32)

    def test_pyav_open_is_never_used(self):
        try:
            import av
        except Exception:  # noqa: BLE001
            self.skipTest("PyAV not installed")
        with mock.patch.object(av, "open", side_effect=AssertionError("PyAV must not decode the voice")), \
                mock.patch.object(sg, "_WHISPER", ("faster", FakeFasterWhisper())):
            sg.whisper_words(self.voice, TEXT)

    def test_subtitles_use_whisper_timing_not_estimate(self):
        with mock.patch.object(sg, "_WHISPER", ("faster", FakeFasterWhisper())), \
                self.assertNoLogs("factory", level="WARNING"):
            words, method = sg.time_words(TEXT, self.voice, 3.0, use_whisper=True)
        self.assertEqual(method, "whisper")
        self.assertEqual(len(words), len(TEXT.split()))

    def test_undecodable_audio_is_reported_and_falls_back(self):
        bad = Path(self.tmp.name) / "broken.wav"
        bad.write_bytes(b"not audio")
        with self.assertRaises(RuntimeError):
            sg.load_audio_16k(bad)
        with mock.patch.object(sg, "_WHISPER", ("faster", FakeFasterWhisper())), \
                self.assertLogs("factory", level="WARNING") as logs:
            _, method = sg.time_words(TEXT, bad, 3.0, use_whisper=True)
        self.assertEqual(method, "estimated")
        self.assertIn("Whisper unavailable", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
