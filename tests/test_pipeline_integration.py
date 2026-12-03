"""End-to-end P0 checks: placeholder rejection, production validation, licence tracking,
mock/production isolation, disabled beep audio, resume.

Runs main.py in a THROWAWAY copy of the project under a Windows-like path
(".../C:/Users/Andrei's PC/gta6") with local stub servers instead of the Claude and
ElevenLabs APIs. Real output/ and assets/ are never touched. Renders 4 short videos
(several minutes), so it is opt-in:

    FACTORY_INTEGRATION_TESTS=1 python -m unittest tests.test_pipeline_integration -v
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

from tests.fixtures.stubs import StubServers, make_voice_mp3  # noqa: E402

RUN = os.environ.get("FACTORY_INTEGRATION_TESTS") == "1"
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
                          str(path)], capture_output=True, text=True, check=True).stdout
    info = json.loads(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    return {"w": v["width"], "h": v["height"], "fps": v["r_frame_rate"],
            "dur": float(info["format"]["duration"]),
            "audio": any(s["codec_type"] == "audio" for s in info["streams"])}


def lufs(path: Path) -> float:
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a", "-af", "ebur128",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    line = [ln for ln in err.splitlines() if ln.strip().startswith("I:")][-1]
    return float(line.split()[1])


@unittest.skipUnless(RUN, "set FACTORY_INTEGRATION_TESTS=1 to run the end-to-end tests (several minutes)")
class PipelineIntegration(unittest.TestCase):
    """Tests run in order (test_01 ... test_09) and share one throwaway project."""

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
        cls.state: dict = {}

    @classmethod
    def tearDownClass(cls):
        cls.stubs.stop()
        cls.tmp.cleanup()

    # ------------------------------------------------------------------
    def run_main(self, *args: str, production_keys: bool = False, timeout: int = 900,
                 extra_env: dict | None = None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("ANTHROPIC_", "ELEVENLABS_", "FACTORY_")) and k != "FORCE_MOCK"}
        # Keys always point at the stubs: in mock mode the request logs must stay EMPTY.
        env.update({"ANTHROPIC_API_KEY": "sk-test-not-a-real-key", "ANTHROPIC_BASE_URL": self.stubs.claude_url,
                    "ELEVENLABS_API_KEY": "test-not-a-real-key", "ELEVENLABS_BASE_URL": self.stubs.eleven_url,
                    "FACTORY_VOICE_ID": "testvoice0000000000", "HOME": self.tmp.name})
        if not production_keys:
            env.pop("ANTHROPIC_API_KEY")
            env.pop("ELEVENLABS_API_KEY")
        env.update(extra_env or {})
        return subprocess.run([sys.executable, "main.py", *args], cwd=self.proj, env=env, capture_output=True,
                              text=True, timeout=timeout)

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

    def set_source(self, sid: str, entry: dict) -> None:
        f = self.p("assets/licenses/sources.json")
        data = json.loads(f.read_text())
        data["sources"][sid] = entry
        f.write_text(json.dumps(data, indent=2))

    # ------------------------------------------------------------------
    def test_01_mock_batch_isolated_offline_and_beep_disabled(self):
        # old beep/whistle test audio from earlier versions must be ignored, not deleted
        old = self.p("assets/sound_effects/_samples/glitch_static_sample.wav")
        old.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=900:d=0.3", str(old)], check=True)
        r = self.run_main("--count", "1", "--mock", "--no-whisper")
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
        self.assertEqual(self.batches("output/videos"), [], "mock output leaked into output/videos")
        (batch,) = self.batches("output/test/videos")
        (video,) = batch.glob("*.mp4")
        info = probe(video)
        self.assertEqual((info["w"], info["h"], info["fps"]), (1080, 1920, "30/1"))
        self.assertTrue(30 <= info["dur"] <= 45.5 and info["audio"], info)
        self.assertAlmostEqual(lufs(video), -14.0, delta=1.0)
        manifest = json.loads((batch / "manifest.json").read_text())
        self.assertEqual(manifest["mode"], "test")
        used = [a["path"] for v in manifest["videos"] for a in v["assets"]]
        self.assertFalse([u for u in used if "glitch_static" in u], "disabled beep audio was used")
        self.assertTrue(old.exists(), "old test audio must not be deleted")
        self.assertEqual(manifest["videos"][0]["assets"] and
                         {a["kind"] for a in manifest["videos"][0]["assets"]} - {"gameplay", "sfx"}, set(),
                         "no music expected (clean master)")
        self.assertEqual(self.stubs.claude_log + self.stubs.eleven_log, [], "mock mode called an API")
        self.state["mock_batch"] = batch.name

    def test_02_mock_resume_stays_isolated_incl_legacy_state(self):
        bid = self.state["mock_batch"]
        f = self.p(f"output/batches/{bid}.json")
        d = json.loads(f.read_text())
        d.pop("mode", None)                       # behave like a batch from an older version
        d["status"] = "partial"
        v = d["videos"][0]
        v["status"] = "pending"
        v["stages"]["render"] = v["stages"]["caption"] = None
        f.write_text(json.dumps(d))
        r = self.run_main("--resume", bid, "--no-whisper")
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
        self.assertEqual(len(list(self.p(f"output/test/videos/{bid}").glob("*.mp4"))), 2)   # original + _v2
        self.assertEqual(self.batches("output/videos"), [])

    def test_03_production_rejects_placeholders(self):
        r = self.run_main("--count", "1", "--no-whisper", production_keys=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Not enough AUTHORIZED gameplay", r.stdout + r.stderr)
        self.assertEqual(self.batches("output/videos"), [])

    def test_04_disguised_placeholders_rejected_in_approved_folder(self):
        doc = self.p("assets/licenses/documents/testcreator_permission.pdf")
        doc.write_text("signed permission (test)")
        self.set_source("creator_testcreator", CREATOR_SOURCE)
        samples = sorted(self.p("assets/gameplay/_samples").glob("*.mp4"))
        dest = self.p("assets/gameplay/creators/testcreator")
        dest.mkdir(parents=True, exist_ok=True)
        for i, s in enumerate(samples[:3]):                      # exact copies, renamed
            shutil.copyfile(s, dest / f"my_drive_{i}.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(samples[3]), "-c", "copy",
                        str(dest / "remuxed_drive.mkv")], check=True)        # remuxed copy
        r = self.run_main("--assets")
        for name in ("my_drive_0.mp4", "my_drive_2.mp4", "remuxed_drive.mkv"):
            line = next(ln for ln in r.stdout.splitlines() if name in ln)
            self.assertIn("TEST", line, r.stdout)
        r = self.run_main("--count", "1", "--no-whisper", production_keys=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Not enough AUTHORIZED gameplay", r.stdout + r.stderr)
        self.assertEqual(self.batches("output/videos"), [])
        for f in dest.iterdir():      # remove the disguised copies before the real production run
            f.unlink()

    def test_05_overlay_requires_individual_asset_link(self):
        for i in range(5):
            self.make_clip(f"assets/gameplay/creators/testcreator/night_city_drive_{i}.mp4",
                           pattern="testsrc2" if i % 2 else "smptehdbars")
        self.make_clip("assets/gameplay/rockstar_trailers/trailer2_part.mp4", seconds=10)
        sfx = self.p("assets/sound_effects/gtatown")
        sfx.mkdir(parents=True)
        for name, expr in (("whoosh_a.wav", "anoisesrc=d=0.5:a=0.4"), ("whoosh_b.wav", "anoisesrc=d=0.6:a=0.3"),
                           ("impact_a.wav", "anoisesrc=d=1.2:a=0.5:c=brown")):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", expr, str(sfx / name)], check=True)
        frame = self.p("assets/graphics/gtatown/frame.png")
        frame.parent.mkdir(parents=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0xFFD000:s=1080x1920,format=rgba",
                        "-vf", "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lt(X,18)+gt(X,1061),230,0)'",
                        "-frames:v", "1", str(frame)], check=True)
        overlay = {"FACTORY_OVERLAY": "assets/graphics/gtatown/frame.png"}
        r = self.run_main("--count", "1", "--no-whisper", production_keys=True, extra_env=overlay)
        self.assertEqual(r.returncode, 1)
        self.assertIn("individual asset link required", r.stdout + r.stderr)
        r = self.run_main("--ingest", "assets/graphics/gtatown/frame.png", "--source", "gtatown_graphics",
                          "--url", GTATOWN_LINK)
        self.assertIn("APPROVED", r.stdout, r.stdout + r.stderr)

    def test_06_production_batch_only_authorized_assets_with_credits(self):
        r = self.run_main("--count", "1", "--no-whisper", production_keys=True,
                          extra_env={"FACTORY_OVERLAY": "assets/graphics/gtatown/frame.png"})
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
        (batch,) = self.batches("output/videos")
        (video,) = batch.glob("*.mp4")
        info = probe(video)
        self.assertEqual((info["w"], info["h"], info["fps"]), (1080, 1920, "30/1"))
        self.assertTrue(30 <= info["dur"] <= 45.5, info)
        self.assertAlmostEqual(lufs(video), -14.0, delta=1.0)
        manifest = json.loads((batch / "manifest.json").read_text())
        self.assertEqual(manifest["mode"], "production")
        assets = manifest["videos"][0]["assets"]
        self.assertTrue(assets and all(a["production_ok"] for a in assets), assets)
        self.assertEqual({a["source"] for a in assets}, {"creator_testcreator", "gtatown_sfx", "gtatown_graphics"})
        self.assertFalse([a for a in assets if "rockstar" in a["path"] or "_samples" in a["path"]])
        cap_dir = self.p(f"output/captions/{batch.name}")
        caption = next(p for p in cap_dir.glob("*.txt") if not p.name.endswith("_credits.txt")).read_text()
        self.assertIn(f"Credit: GTA Town, via gtatown.com - {GTATOWN_LINK}", caption)
        self.assertIn("Gameplay: @testcreator", caption)
        self.assertTrue(list(cap_dir.glob("*_credits.txt")))
        self.assertTrue(self.stubs.claude_log and self.stubs.eleven_log)
        self.state["prod_batch"] = batch.name

    def test_07_resume_replans_unauthorized_shot(self):
        bid = self.state["prod_batch"]
        f = self.p(f"output/batches/{bid}.json")
        d = json.loads(f.read_text())
        d["status"] = "partial"
        v = d["videos"][0]
        v["status"] = "pending"
        v["stages"]["footage"]["shots"][1]["path"] = str(self.p("assets/gameplay/rockstar_trailers/trailer2_part.mp4"))
        v["stages"]["render"] = v["stages"]["caption"] = None
        f.write_text(json.dumps(d))
        r = self.run_main("--resume", bid, "--no-whisper", production_keys=True,
                          extra_env={"FACTORY_OVERLAY": "assets/graphics/gtatown/frame.png"})
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
        d = json.loads(f.read_text())
        assets = d["videos"][0]["stages"]["render"]["assets"]
        self.assertFalse([a for a in assets if "rockstar" in a["path"]])
        self.assertEqual(len(list(self.p(f"output/videos/{bid}").glob("*.mp4"))), 2)   # never overwritten

    def test_08_changed_file_blocked_by_checksum(self):
        clip = self.make_clip("incoming/creator_take9.mp4", seconds=4)
        r = self.run_main("--ingest", str(clip), "--source", "creator_testcreator")
        self.assertIn("APPROVED", r.stdout, r.stdout + r.stderr)
        stored = self.p("assets/gameplay/creators/testcreator/creator_take9.mp4")
        with open(stored, "ab") as fh:
            fh.write(b"changed after approval")
        r = self.run_main("--assets")
        self.assertIn("sha256 mismatch", r.stdout)

    def test_09_legacy_test_outputs_reported_then_moved_only_with_confirm(self):
        legacy = self.p("output/videos/batch_legacy_mock")
        legacy.mkdir(parents=True)
        (legacy / "01_old.mp4").write_bytes(b"old mock render")
        (legacy / "manifest.json").write_text(json.dumps({"batch_id": "batch_legacy_mock", "llm_mock": True}))
        r = self.run_main("--quarantine-legacy")
        self.assertIn("batch_legacy_mock", r.stdout)
        self.assertTrue((legacy / "01_old.mp4").exists(), "report-only run must not change anything")
        r = self.run_main("--quarantine-legacy", "--confirm")
        moved = self.p("output/test/legacy/videos/batch_legacy_mock/01_old.mp4")
        self.assertTrue(moved.exists(), r.stdout + r.stderr)
        self.assertEqual(moved.read_bytes(), b"old mock render")
        self.assertTrue((self.p("output/videos") / self.state["prod_batch"]).exists(), "production batch must stay")


if __name__ == "__main__":
    unittest.main()
