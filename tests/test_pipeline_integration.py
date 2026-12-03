"""End-to-end P0 checks: placeholder rejection, production validation, licence tracking,
mock/production isolation, disabled beep audio, resume.

Runs main.py in a THROWAWAY copy of the project under a Windows-like path
(".../C:/Users/Andrei's PC/gta6") with local stub servers instead of the Claude and
ElevenLabs APIs. Real output/ and assets/ are never touched. Renders 4 short videos
(several minutes), so it is opt-in:

    FACTORY_INTEGRATION_TESTS=1 python -m unittest tests.test_pipeline_integration -v

Every test builds the prerequisites it needs through cached helpers (`_mock_batch`,
`_production_files`, `_prod_batch`, ...), so any single test can run on its own and one
failure is reported as "prerequisite ... failed", never as KeyError in later tests.

main.py always runs with PYTHONIOENCODING=cp1252 (what Windows uses for piped
stdout/stderr) and every run asserts there was no "Logging error"/UnicodeEncodeError.

Voice: without espeak-ng the offline mock voice is a SILENT test track. Voice-dependent
checks are then skipped with an explicit reason, and test_01c verifies that a silent track
is reported as "NO VOICEOVER" in the manifest and the summary.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from src.voice_generator import find_espeak  # noqa: E402
from tests.fixtures.stubs import StubServers, make_voice_mp3  # noqa: E402

RUN = os.environ.get("FACTORY_INTEGRATION_TESTS") == "1"
HAS_ESPEAK = find_espeak() is not None
NO_ESPEAK_REASON = ("espeak-ng is not installed: the offline mock voice is a silent test track, so the "
                    "voice-dependent checks (voiceover present, -14 LUFS) cannot run. Install espeak-ng; "
                    "test_01c separately checks that a silent track is flagged as NO VOICEOVER.")
OVERLAY = {"FACTORY_OVERLAY": "assets/graphics/gtatown/frame.png"}
CREATOR_SOURCE = {
    "name": "Gameplay by @testcreator", "owner": "Test Creator", "kinds": ["gameplay"],
    "folders": ["assets/gameplay/creators/testcreator"], "license": "written permission",
    "status": "approved", "commercial_use": True, "monetization": True, "modification": True,
    "requires_permission_document": True,
    "permission_document": "assets/licenses/documents/testcreator_permission.pdf",
    "attribution": {"required": True, "text": "Gameplay: @testcreator", "asset_link": "optional"},
}
GTATOWN_LINK = "https://gtatown.com/templates/test-frame"


def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                          str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         check=True).stdout
    info = json.loads(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    return {"w": v["width"], "h": v["height"], "fps": v["r_frame_rate"],
            "dur": float(info["format"]["duration"]),
            "audio": any(s["codec_type"] == "audio" for s in info["streams"])}


def lufs(path: Path) -> float:
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a", "-af", "ebur128",
                          "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8",
                         errors="replace").stderr
    line = [ln for ln in err.splitlines() if ln.strip().startswith("I:")][-1]
    return float(line.split()[1])


@unittest.skipUnless(RUN, "set FACTORY_INTEGRATION_TESTS=1 to run the end-to-end tests (several minutes)")
class PipelineIntegration(unittest.TestCase):
    """All tests share one throwaway project. Prerequisites are built on demand by cached
    helpers, so tests are independent of each other's order and outcome."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="gta6_it_")
        cls.proj = Path(cls.tmp.name) / "C:" / "Users" / "Andrei's PC" / "gta6"
        cls.proj.mkdir(parents=True)
        for name in ("main.py", "config.py"):
            shutil.copy2(REPO / name, cls.proj / name)
        shutil.copytree(REPO / "src", cls.proj / "src", ignore=shutil.ignore_patterns("__pycache__"))
        (cls.proj / "assets" / "licenses" / "documents").mkdir(parents=True)
        shutil.copytree(REPO / "assets" / "fonts", cls.proj / "assets" / "fonts")
        shutil.copy2(REPO / "assets" / "licenses" / "sources.json", cls.proj / "assets" / "licenses" / "sources.json")
        cls.stubs = StubServers(make_voice_mp3(Path(cls.tmp.name) / "voice.mp3"))
        cls.cache: dict = {}
        cls.errors: dict = {}

    @classmethod
    def tearDownClass(cls):
        cls.stubs.stop()
        cls.tmp.cleanup()

    # ------------------------------------------------------------------ plumbing
    def run_main(self, *args: str, production_keys: bool = False, timeout: int = 900,
                 extra_env: dict | None = None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("ANTHROPIC_", "ELEVENLABS_", "FACTORY_", "PYTHONUTF8")) and k != "FORCE_MOCK"}
        # Keys always point at the stubs: in mock mode the request logs must stay EMPTY.
        env.update({"ANTHROPIC_API_KEY": "sk-test-not-a-real-key", "ANTHROPIC_BASE_URL": self.stubs.claude_url,
                    "ELEVENLABS_API_KEY": "test-not-a-real-key", "ELEVENLABS_BASE_URL": self.stubs.eleven_url,
                    "FACTORY_VOICE_ID": "testvoice0000000000", "HOME": self.tmp.name,
                    # what Windows uses for piped stdout/stderr (regression: cp1252 crashes)
                    "PYTHONIOENCODING": "cp1252"})
        if not production_keys:
            env.pop("ANTHROPIC_API_KEY")
            env.pop("ELEVENLABS_API_KEY")
        env.update(extra_env or {})
        r = subprocess.run([sys.executable, "main.py", *args], cwd=self.proj, env=env, capture_output=True,
                           encoding="cp1252", errors="replace", timeout=timeout)
        for bad in ("Logging error", "UnicodeEncodeError", "UnicodeDecodeError"):
            self.assertNotIn(bad, r.stdout + r.stderr, f"console encoding failure in main.py {args}:\n{r.stderr[-3000:]}")
        return r

    def run_batch(self, *args: str, **kw) -> tuple[subprocess.CompletedProcess, Path | None]:
        """Run a batch; return the process and the NEW batch folder (production or test)."""
        before = set(self.batches("output/videos") + self.batches("output/test/videos"))
        r = self.run_main(*args, **kw)
        new = [b for b in self.batches("output/videos") + self.batches("output/test/videos") if b not in before]
        self.assertLessEqual(len(new), 1, new)
        return r, (new[0] if new else None)

    def prereq(self, name: str, build):
        """Build a shared prerequisite once. A failed prerequisite is reported clearly (and
        not re-run) in every test that needs it - never as KeyError."""
        if name in self.cache:
            return self.cache[name]
        if name in self.errors:
            self.fail(f"prerequisite '{name}' failed earlier in this run:\n{self.errors[name]}")
        try:
            self.cache[name] = build()
        except Exception as exc:          # incl. AssertionError
            self.errors[name] = f"{type(exc).__name__}: {exc}"[-4000:]
            self.fail(f"prerequisite '{name}' failed:\n{self.errors[name]}")
        return self.cache[name]

    @staticmethod
    def out(r: subprocess.CompletedProcess) -> str:
        return r.stdout[-3000:] + r.stderr[-3000:]

    def p(self, rel: str) -> Path:
        return self.proj / rel

    def batches(self, folder: str) -> list[Path]:
        d = self.p(folder)
        return sorted(x for x in d.iterdir() if x.is_dir()) if d.is_dir() else []

    def make_clip(self, rel: str, seconds: int = 24, pattern: str = "testsrc2") -> Path:
        out = self.p(rel)
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"{pattern}=s=640x360:r=30:d={seconds}",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)], check=True)
        return out

    def make_frame(self, rel: str, color: str) -> Path:
        out = self.p(rel)
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=1080x1920,format=rgba",
                        "-vf", "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lt(X,18)+gt(X,1061),230,0)'",
                        "-frames:v", "1", str(out)], check=True)
        return out

    def set_source(self, sid: str, entry: dict) -> None:
        f = self.p("assets/licenses/sources.json")
        data = json.loads(f.read_text(encoding="utf-8"))
        data["sources"][sid] = entry
        f.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def manifest(self, batch: Path) -> dict:
        return json.loads((batch / "manifest.json").read_text(encoding="utf-8"))

    # ------------------------------------------------------------------ prerequisites
    def _mock_batch(self) -> dict:
        def build():
            # old beep/whistle test audio from earlier versions must be ignored, not deleted
            old = self.p("assets/sound_effects/_samples/glitch_static_sample.wav")
            old.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=900:d=0.3", str(old)],
                           check=True)
            r, batch = self.run_batch("--count", "1", "--mock", "--no-whisper")
            self.assertEqual(r.returncode, 0, self.out(r))
            self.assertIsNotNone(batch, self.out(r))
            return {"batch": batch, "stdout": r.stdout, "old_audio": old}
        return self.prereq("mock_batch", build)

    def _creator_source(self) -> str:
        def build():
            self.p("assets/licenses/documents/testcreator_permission.pdf").write_text("signed permission (test)")
            self.set_source("creator_testcreator", CREATOR_SOURCE)
            return "creator_testcreator"
        return self.prereq("creator_source", build)

    def _production_files(self) -> bool:
        def build():
            self._creator_source()
            for i in range(5):
                self.make_clip(f"assets/gameplay/creators/testcreator/night_city_drive_{i}.mp4",
                               pattern="testsrc2" if i % 2 else "smptehdbars")
            self.make_clip("assets/gameplay/rockstar_trailers/trailer2_part.mp4", seconds=10)
            sfx = self.p("assets/sound_effects/gtatown")
            sfx.mkdir(parents=True, exist_ok=True)
            for name, expr in (("whoosh_a.wav", "anoisesrc=d=0.5:a=0.4"), ("whoosh_b.wav", "anoisesrc=d=0.6:a=0.3"),
                               ("impact_a.wav", "anoisesrc=d=1.2:a=0.5:c=brown")):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", expr, str(sfx / name)], check=True)
            self.make_frame("assets/graphics/gtatown/frame.png", "0xFFD000")
            return True
        return self.prereq("production_files", build)

    def _overlay_approved(self) -> bool:
        def build():
            self._production_files()
            r = self.run_main("--ingest", "assets/graphics/gtatown/frame.png", "--source", "gtatown_graphics",
                              "--url", GTATOWN_LINK)
            self.assertIn("APPROVED", r.stdout, self.out(r))
            return True
        return self.prereq("overlay_approved", build)

    def _prod_batch(self) -> dict:
        def build():
            self._overlay_approved()
            r, batch = self.run_batch("--count", "1", "--no-whisper", production_keys=True, extra_env=OVERLAY)
            self.assertEqual(r.returncode, 0, self.out(r))
            self.assertIsNotNone(batch, self.out(r))
            return {"batch": batch, "stdout": r.stdout,
                    "api_called": bool(self.stubs.claude_log and self.stubs.eleven_log)}
        return self.prereq("prod_batch", build)

    def _no_authorized_footage_yet(self) -> None:
        if "production_files" in self.cache:
            self.skipTest("authorized footage was already added to the shared project by another test; "
                          "run this test on its own (or the whole class in order) to check the rejection")

    # ------------------------------------------------------------------ tests
    def test_01_mock_batch_isolated_offline_and_beep_disabled(self):
        m = self._mock_batch()
        batch = m["batch"]
        self.assertEqual(batch.parent, self.p("output/test/videos"), "mock output must go to output/test/videos")
        self.assertFalse(self.p(f"output/videos/{batch.name}").exists(), "mock output leaked into output/videos")
        (video,) = batch.glob("*.mp4")
        info = probe(video)
        self.assertEqual((info["w"], info["h"], info["fps"]), (1080, 1920, "30/1"))
        self.assertTrue(30 <= info["dur"] <= 45.5 and info["audio"], info)
        manifest = self.manifest(batch)
        self.assertEqual(manifest["mode"], "test")
        used = [a["path"] for v in manifest["videos"] for a in v["assets"]]
        self.assertFalse([u for u in used if "glitch_static" in u], "disabled beep audio was used")
        self.assertTrue(m["old_audio"].exists(), "old test audio must not be deleted")
        self.assertEqual(manifest["videos"][0]["assets"] and
                         {a["kind"] for a in manifest["videos"][0]["assets"]} - {"gameplay", "sfx"}, set(),
                         "no music expected (clean master)")
        self.assertEqual(self.stubs.claude_log + self.stubs.eleven_log, [], "mock mode called an API")
        # the manifest/summary must say what the voice really is
        row = manifest["videos"][0]
        self.assertEqual(row["voiceover"], row["voice_engine"] != "silent", row)
        self.assertEqual("NO VOICEOVER" in m["stdout"], row["voice_engine"] == "silent", m["stdout"])

    @unittest.skipUnless(HAS_ESPEAK, NO_ESPEAK_REASON)
    def test_01b_mock_voiceover_present_and_loudness(self):
        batch = self._mock_batch()["batch"]
        row = self.manifest(batch)["videos"][0]
        self.assertEqual((row["voice_engine"], row["voiceover"]), ("espeak-ng", True), row)
        self.assertAlmostEqual(lufs(next(batch.glob("*.mp4"))), -14.0, delta=1.0)

    def test_01c_silent_offline_voice_is_flagged_not_claimed(self):
        r, batch = self.run_batch("--count", "1", "--mock", "--no-whisper",
                                  extra_env={"FACTORY_OFFLINE_VOICE": "silent"})
        self.assertEqual(r.returncode, 0, self.out(r))
        self.assertEqual(batch.parent, self.p("output/test/videos"))
        row = self.manifest(batch)["videos"][0]
        self.assertEqual((row["voice_engine"], row["voiceover"]), ("silent", False), row)
        self.assertIn("NO VOICEOVER (silent test track)", r.stdout)
        self.assertIn("FACTORY_OFFLINE_VOICE=silent", r.stdout)
        info = probe(next(batch.glob("*.mp4")))
        self.assertEqual((info["w"], info["h"]), (1080, 1920))

    def test_01d_piper_voice_in_mock_batch_and_resume(self):
        """Full batch with FACTORY_OFFLINE_VOICE=piper (a fake `piper` module - no model download)."""
        from tests.test_piper import FAKE_PIPER

        fake = Path(self.tmp.name) / "fakepiper"
        (fake / "piper").mkdir(parents=True, exist_ok=True)
        (fake / "piper" / "__init__.py").write_text("", encoding="utf-8")
        (fake / "piper" / "__main__.py").write_text(FAKE_PIPER, encoding="utf-8")
        model = self.p("assets/voices/piper/en_US-test-medium.onnx")
        model.parent.mkdir(parents=True, exist_ok=True)
        model.write_bytes(b"not a real onnx model")
        model.with_name(model.name + ".json").write_text(json.dumps({"num_speakers": 904}), encoding="utf-8")
        env = {"FACTORY_OFFLINE_VOICE": "piper", "PYTHONPATH": str(fake),
               "FACTORY_PIPER_MODEL": r"assets\voices\piper\en_US-test-medium.onnx" if os.name == "nt"
               else "assets/voices/piper/en_US-test-medium.onnx"}
        r, batch = self.run_batch("--count", "1", "--mock", "--no-whisper", extra_env=env)
        self.assertEqual(r.returncode, 0, self.out(r))
        self.assertEqual(batch.parent, self.p("output/test/videos"))
        row = self.manifest(batch)["videos"][0]
        self.assertEqual((row["voice_engine"], row["voiceover"]), ("piper", True), row)
        self.assertNotIn("NO VOICEOVER", r.stdout)
        video = next(batch.glob("*.mp4"))
        info = probe(video)
        self.assertEqual((info["w"], info["h"], info["fps"]), (1080, 1920, "30/1"))
        self.assertTrue(30 <= info["dur"] <= 45.5 and info["audio"], info)
        self.assertAlmostEqual(lufs(video), -14.0, delta=1.0)
        self.assertEqual(self.stubs.claude_log + self.stubs.eleven_log, [], "mock mode called an API")
        # resume re-renders with the stored Piper voice (no new voice, no API)
        f = self.p(f"output/batches/{batch.name}.json")
        d = json.loads(f.read_text(encoding="utf-8"))
        d["status"] = "partial"
        d["videos"][0]["status"] = "pending"
        d["videos"][0]["stages"]["render"] = d["videos"][0]["stages"]["caption"] = None
        f.write_text(json.dumps(d), encoding="utf-8")
        r = self.run_main("--resume", batch.name, "--no-whisper", extra_env=env)
        self.assertEqual(r.returncode, 0, self.out(r))
        self.assertEqual(len(list(batch.glob("*.mp4"))), 2)
        d = json.loads(f.read_text(encoding="utf-8"))
        self.assertEqual(d["videos"][0]["stages"]["voice"]["engine"], "piper")

    def test_02_mock_resume_stays_isolated_incl_legacy_state(self):
        bid = self._mock_batch()["batch"].name
        f = self.p(f"output/batches/{bid}.json")
        d = json.loads(f.read_text(encoding="utf-8"))
        d.pop("mode", None)                       # behave like a batch from an older version
        d["status"] = "partial"
        v = d["videos"][0]
        v["status"] = "pending"
        v["stages"]["render"] = v["stages"]["caption"] = None
        f.write_text(json.dumps(d), encoding="utf-8")
        before = len(list(self.p(f"output/test/videos/{bid}").glob("*.mp4")))
        r = self.run_main("--resume", bid, "--no-whisper")
        self.assertEqual(r.returncode, 0, self.out(r))
        self.assertEqual(len(list(self.p(f"output/test/videos/{bid}").glob("*.mp4"))), before + 1)  # + _v2
        self.assertFalse(self.p(f"output/videos/{bid}").exists(), "resumed mock batch leaked into output/videos")

    def test_03_production_rejects_placeholders(self):
        self._no_authorized_footage_yet()
        self._mock_batch()                        # creates the placeholder samples
        r, batch = self.run_batch("--count", "1", "--no-whisper", production_keys=True)
        self.assertEqual(r.returncode, 1, self.out(r))
        self.assertIn("Not enough AUTHORIZED gameplay", r.stdout + r.stderr)
        self.assertIsNone(batch, "nothing may be exported")

    def test_04_disguised_placeholders_rejected_in_approved_folder(self):
        self._no_authorized_footage_yet()
        self._mock_batch()
        self._creator_source()
        samples = sorted(self.p("assets/gameplay/_samples").glob("*.mp4"))
        self.assertGreaterEqual(len(samples), 4, "placeholder samples missing")
        dest = self.p("assets/gameplay/creators/testcreator")
        dest.mkdir(parents=True, exist_ok=True)
        copies = [dest / f"my_drive_{i}.mp4" for i in range(3)] + [dest / "remuxed_drive.mkv"]
        try:
            for s, c in zip(samples[:3], copies):                  # exact copies, renamed
                shutil.copyfile(s, c)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(samples[3]), "-c", "copy", str(copies[3])],
                           check=True)                               # remuxed copy
            r = self.run_main("--assets")
            for name in ("my_drive_0.mp4", "my_drive_2.mp4", "remuxed_drive.mkv"):
                line = next((ln for ln in r.stdout.splitlines() if name in ln), "")
                self.assertIn("TEST", line, r.stdout)
            r, batch = self.run_batch("--count", "1", "--no-whisper", production_keys=True)
            self.assertEqual(r.returncode, 1, self.out(r))
            self.assertIn("Not enough AUTHORIZED gameplay", r.stdout + r.stderr)
            self.assertIsNone(batch, "nothing may be exported")
        finally:
            for c in copies:      # only the disguised copies this test made
                c.unlink(missing_ok=True)

    def test_05_overlay_requires_individual_asset_link(self):
        self._production_files()
        # a GTA Town graphic that was never ingested with its own asset link
        self.make_frame("assets/graphics/gtatown/frame_unlinked.png", "0x00C8FF")
        r, batch = self.run_batch("--count", "1", "--no-whisper", production_keys=True,
                                  extra_env={"FACTORY_OVERLAY": "assets/graphics/gtatown/frame_unlinked.png"})
        self.assertEqual(r.returncode, 1, self.out(r))
        self.assertIn("individual asset link required", r.stdout + r.stderr)
        self.assertIsNone(batch)
        self.assertTrue(self._overlay_approved())

    def test_06_production_batch_only_authorized_assets_with_credits(self):
        prod = self._prod_batch()
        batch = prod["batch"]
        self.assertEqual(batch.parent, self.p("output/videos"))
        (video,) = batch.glob("*.mp4")
        info = probe(video)
        self.assertEqual((info["w"], info["h"], info["fps"]), (1080, 1920, "30/1"))
        self.assertTrue(30 <= info["dur"] <= 45.5, info)
        self.assertAlmostEqual(lufs(video), -14.0, delta=1.0)
        manifest = self.manifest(batch)
        self.assertEqual(manifest["mode"], "production")
        row = manifest["videos"][0]
        self.assertEqual((row["voice_engine"], row["voiceover"]), ("elevenlabs", True), row)
        assets = row["assets"]
        self.assertTrue(assets and all(a["production_ok"] for a in assets), assets)
        self.assertEqual({a["source"] for a in assets}, {"creator_testcreator", "gtatown_sfx", "gtatown_graphics"})
        self.assertFalse([a for a in assets if "rockstar" in a["path"] or "_samples" in a["path"]])
        cap_dir = self.p(f"output/captions/{batch.name}")
        caption = next(p for p in cap_dir.glob("*.txt")
                       if not p.name.endswith("_credits.txt")).read_text(encoding="utf-8")
        self.assertIn(f"Credit: GTA Town, via gtatown.com - {GTATOWN_LINK}", caption)
        self.assertIn("Gameplay: @testcreator", caption)
        self.assertTrue(list(cap_dir.glob("*_credits.txt")))
        self.assertTrue(prod["api_called"])

    def test_07_resume_replans_unauthorized_shot(self):
        bid = self._prod_batch()["batch"].name
        f = self.p(f"output/batches/{bid}.json")
        d = json.loads(f.read_text(encoding="utf-8"))
        d["status"] = "partial"
        v = d["videos"][0]
        v["status"] = "pending"
        v["stages"]["footage"]["shots"][1]["path"] = str(self.p("assets/gameplay/rockstar_trailers/trailer2_part.mp4"))
        v["stages"]["render"] = v["stages"]["caption"] = None
        f.write_text(json.dumps(d), encoding="utf-8")
        before = len(list(self.p(f"output/videos/{bid}").glob("*.mp4")))
        r = self.run_main("--resume", bid, "--no-whisper", production_keys=True, extra_env=OVERLAY)
        self.assertEqual(r.returncode, 0, self.out(r))
        d = json.loads(f.read_text(encoding="utf-8"))
        assets = d["videos"][0]["stages"]["render"]["assets"]
        self.assertFalse([a for a in assets if "rockstar" in a["path"]])
        self.assertEqual(len(list(self.p(f"output/videos/{bid}").glob("*.mp4"))), before + 1)   # never overwritten

    def test_08_changed_file_blocked_by_checksum(self):
        self._creator_source()
        clip = self.make_clip("incoming/creator_take9.mp4", seconds=4)
        r = self.run_main("--ingest", str(clip), "--source", "creator_testcreator")
        self.assertIn("APPROVED", r.stdout, self.out(r))
        stored = self.p("assets/gameplay/creators/testcreator/creator_take9.mp4")
        with open(stored, "ab") as fh:
            fh.write(b"changed after approval")
        r = self.run_main("--assets")
        self.assertIn("sha256 mismatch", r.stdout)

    def test_09_legacy_test_outputs_reported_then_moved_only_with_confirm(self):
        # self-contained: its own legacy mock batch AND its own production batch folder
        legacy = self.p("output/videos/batch_legacy_mock")
        legacy.mkdir(parents=True)
        (legacy / "01_old.mp4").write_bytes(b"old mock render")
        (legacy / "manifest.json").write_text(json.dumps({"batch_id": "batch_legacy_mock", "llm_mock": True}))
        keep = self.p("output/videos/batch_real_production")
        keep.mkdir(parents=True)
        (keep / "01_real.mp4").write_bytes(b"real render")
        (keep / "manifest.json").write_text(json.dumps({"batch_id": "batch_real_production", "mode": "production"}))
        r = self.run_main("--quarantine-legacy")
        self.assertIn("batch_legacy_mock", r.stdout, self.out(r))
        self.assertNotIn("batch_real_production", r.stdout)
        self.assertTrue((legacy / "01_old.mp4").exists(), "report-only run must not change anything")
        r = self.run_main("--quarantine-legacy", "--confirm")
        moved = self.p("output/test/legacy/videos/batch_legacy_mock/01_old.mp4")
        self.assertTrue(moved.exists(), self.out(r))
        self.assertEqual(moved.read_bytes(), b"old mock render")
        self.assertEqual((keep / "01_real.mp4").read_bytes(), b"real render", "production batch must stay")
        if "prod_batch" in self.cache:
            self.assertTrue(self.cache["prod_batch"]["batch"].exists(), "production batch must stay")


if __name__ == "__main__":
    unittest.main()
