"""Rights registry, production/test isolation and attribution.

Run:  python -m unittest discover -s tests -v      (or: python -m pytest tests)
"""
from __future__ import annotations

import datetime as dt
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from src.asset_registry import Registry, collect_credits  # noqa: E402

SHIPPED = json.loads((config.SOURCES_FILE).read_text(encoding="utf-8"))


def reg(extra_sources: dict | None = None, assets: dict | None = None) -> Registry:
    data = json.loads(json.dumps(SHIPPED))
    data["sources"].update(extra_sources or {})
    data["assets"].update(assets or {})
    return Registry(data, Path(tempfile.gettempdir()) / "unused_sources.json")


class RegistryTests(unittest.TestCase):
    def test_shipped_registry_is_valid(self):
        self.assertEqual(reg().problems(), [])

    def test_placeholders_are_test_only(self):
        r = reg().rights("assets/gameplay/_samples/night_city_sample.mp4", "gameplay")
        self.assertEqual(r.status, "test_only")
        self.assertFalse(r.production_ok)

    def test_rockstar_trailers_blocked_by_default(self):
        for monetized in (True, False):
            r = reg().rights("assets/gameplay/rockstar_trailers/trailer2_0042.mp4", "gameplay", monetized)
            self.assertEqual(r.status, "blocked_pending_permission")
            self.assertFalse(r.production_ok)

    def test_unregistered_file_blocked(self):
        r = reg().rights("assets/gameplay/random_download.mp4", "gameplay")
        self.assertEqual(r.status, "unregistered")
        self.assertFalse(r.production_ok)

    def test_gtatown_graphic_needs_individual_link_then_credits_it(self):
        path = "assets/graphics/gtatown/frame_red.png"
        self.assertFalse(reg().rights(path, "graphics").production_ok)
        url = "https://gtatown.com/assets/frame-red"
        r = reg(assets={path: {"source": "gtatown_graphics", "url": url}}).rights(path, "graphics")
        self.assertTrue(r.production_ok, r.reasons)
        self.assertTrue(r.credit.startswith("Credit: GTA Town, via gtatown.com"))
        self.assertIn(url, r.credit)
        self.assertIn("CC BY 4.0", r.credit)
        self.assertEqual(r.credit_short, "Credit: GTA Town, via gtatown.com")

    def test_gtatown_cc0_sfx_allowed_and_credited(self):
        r = reg().rights("assets/sound_effects/gtatown/whoosh_01.wav", "sfx")
        self.assertTrue(r.production_ok, r.reasons)
        self.assertEqual(collect_credits([r], short=True), ["Credit: GTA Town, via gtatown.com"])

    def test_credits_deduplicated(self):
        path = "assets/graphics/gtatown/frame.png"
        r = reg(assets={path: {"source": "gtatown_graphics", "url": "https://gtatown.com/x"}})
        lines = collect_credits([r.rights(path, "graphics"), r.rights("assets/sound_effects/gtatown/a.wav", "sfx")])
        self.assertEqual(len(lines), 1)
        self.assertIn("https://gtatown.com/x", lines[0])

    def test_music_requires_individual_licence_review(self):
        path = "assets/music/gtatown/night_drive.mp3"
        self.assertEqual(reg().rights(path, "music").status, "review_required")
        approved = {path: {"status": "approved", "license": "Example commercial licence",
                           "commercial_use": True, "monetization": True, "url": "https://gtatown.com/m/1"}}
        self.assertTrue(reg(assets=approved).rights(path, "music").production_ok)

    def test_monetization_flag(self):
        src = {"nonmon": {"name": "x", "kinds": ["gameplay"], "folders": ["assets/gameplay/nonmon"],
                          "status": "approved", "commercial_use": True, "monetization": False}}
        p = "assets/gameplay/nonmon/a.mp4"
        self.assertFalse(reg(src).rights(p, "gameplay", monetized=True).production_ok)
        self.assertTrue(reg(src).rights(p, "gameplay", monetized=False).production_ok)

    def test_creator_permission_document_and_expiry(self):
        base = {"name": "c", "kinds": ["gameplay"], "folders": ["assets/gameplay/creators/c"],
                "status": "approved", "commercial_use": True, "monetization": True,
                "requires_permission_document": True,
                "attribution": {"required": True, "text": "Gameplay: @c"}}
        p = "assets/gameplay/creators/c/clip.mp4"
        missing = dict(base, permission_document="assets/licenses/documents/does_not_exist.pdf")
        self.assertIn("permission document missing", " ".join(reg({"c": missing}).rights(p, "gameplay").reasons))
        with tempfile.NamedTemporaryFile(dir=config.ROOT, suffix=".pdf") as doc:
            rel = Path(doc.name).relative_to(config.ROOT).as_posix()
            ok = dict(base, permission_document=rel)
            self.assertIn("permission document is empty", " ".join(reg({"c": ok}).rights(p, "gameplay").reasons))
            doc.write(b"signed permission"); doc.flush()
            self.assertTrue(reg({"c": ok}).rights(p, "gameplay").production_ok)
            expired = dict(ok, valid_until=(dt.date.today() - dt.timedelta(days=1)).isoformat())
            self.assertFalse(reg({"c": expired}).rights(p, "gameplay").production_ok)

    def test_wrong_kind_blocked(self):
        r = reg().rights("assets/sound_effects/gtatown/x.wav", "music")
        self.assertFalse(r.production_ok)


class FootageLibraryTests(unittest.TestCase):
    def test_production_library_rejects_placeholders(self):
        from src.footage_selector import FootageLibrary

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / config.SAMPLE_SUBDIR
            d.mkdir()
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=2",
                            str(d / "night_sample.mp4")], check=True)
            test_lib = FootageLibrary(root=Path(tmp), production=False).scan()
            self.assertEqual(len(test_lib.clips), 1)
            self.assertTrue(test_lib.using_samples)
            prod = FootageLibrary(root=Path(tmp), production=True).scan()
            self.assertEqual(prod.clips, [])
            self.assertIn("Not enough AUTHORIZED gameplay", prod.production_problem())


class ModeTests(unittest.TestCase):
    def test_output_isolation_and_legacy_states(self):
        from src.batch_generator import BatchState

        legacy_mock = BatchState({"batch_id": "batch_x", "llm_mock": True, "voice_mock": True, "videos": []})
        self.assertEqual(legacy_mock.mode, "test")
        self.assertEqual(legacy_mock.output_dirs()[0], config.TEST_VIDEOS_DIR / "batch_x")
        prod = BatchState({"batch_id": "batch_y", "llm_mock": False, "voice_mock": False, "videos": []})
        self.assertEqual(prod.mode, "production")
        self.assertEqual(prod.output_dirs()[0], config.VIDEOS_DIR / "batch_y")
        # --mock-voice with real Claude is still a TEST batch
        mixed = BatchState.create(1, llm_mock=False, voice_mock=True, seed=1)
        self.assertEqual(mixed.mode, "test")

    def test_caption_contains_credits(self):
        from src.script_generator import build_caption

        script = {"caption": "Hear me out 👀", "hashtags": ["#gta6", "#gta6theory"]}
        cap = build_caption(script, ["Credit: GTA Town, via gtatown.com - https://gtatown.com/a/1 (CC BY 4.0)"])
        self.assertIn("Credit: GTA Town, via gtatown.com - https://gtatown.com/a/1", cap)
        self.assertIn("not confirmed", cap)

    def test_default_is_clean_master_and_production_sfx_are_filtered(self):
        from src.video_editor import plan_audio

        self.assertEqual(config.MUSIC_PROVIDER, "none")
        plan = plan_audio(duration=40, mood="tense", cut_times=[0, 2, 4, 6], outro_start=30,
                          rng=random.Random(1), production=True)
        self.assertIsNone(plan["music"])
        for c in plan["cues"]:   # anything chosen in production must be approved
            from src.asset_registry import get_registry
            self.assertTrue(get_registry().rights(c["path"], "sfx").production_ok)


if __name__ == "__main__":
    unittest.main()


class StrictPlaceholderTests(unittest.TestCase):
    """Placeholders must be recognised even when renamed, copied or re-muxed into an
    approved folder. Uses a temporary cache so the real output/.cache is untouched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (config.CACHE_DIR, config.PLACEHOLDER_HASHES_FILE)
        config.CACHE_DIR = Path(self.tmp.name) / "cache"
        config.PLACEHOLDER_HASHES_FILE = config.CACHE_DIR / "placeholder_hashes.json"
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        config.CACHE_DIR, config.PLACEHOLDER_HASHES_FILE = self.saved
        self.tmp.cleanup()

    def _clip(self, name: str, tagged: bool) -> Path:
        out = self.dir / name
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:d=1:r=10"]
        if tagged:
            cmd += ["-metadata", f"comment={config.PLACEHOLDER_TAG}"]
        subprocess.run(cmd + [str(out)], check=True)
        return out

    def _approved(self, path: Path):
        src = {"t": {"name": "t", "kinds": ["gameplay"], "folders": [Path(self.tmp.name).as_posix()],
                     "status": "approved", "commercial_use": True, "monetization": True}}
        return reg(src).rights(path, "gameplay")

    def test_metadata_tag_detected_after_rename_and_remux(self):
        orig = self._clip("generated.mp4", tagged=True)
        remux = self.dir / "my_drive.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(orig), "-c", "copy", str(remux)], check=True)
        r = self._approved(remux)
        self.assertEqual(r.status, "test_only")
        self.assertIn("metadata tag", r.reasons[0])

    def test_recorded_hash_detected_after_copy(self):
        from src.asset_registry import record_placeholder
        import shutil

        orig = self._clip("untagged_generated.mp4", tagged=False)
        record_placeholder(orig)
        copy = self.dir / "beach_drive.mp4"
        shutil.copyfile(orig, copy)
        r = self._approved(copy)
        self.assertEqual(r.status, "test_only")
        self.assertIn("sha256 match", r.reasons[0])

    def test_name_marker_and_real_clip(self):
        self.assertEqual(self._approved(self._clip("night_city_sample.mp4", False)).status, "test_only")
        real = self._approved(self._clip("night_city_drive.mp4", False))
        self.assertTrue(real.production_ok, real.reasons)

    def test_checksum_mismatch_blocks_changed_file(self):
        from src.asset_registry import file_sha256

        clip = self._clip("creator_take1.mp4", False)
        sha = file_sha256(clip)
        src = {"t": {"name": "t", "kinds": ["gameplay"], "folders": [Path(self.tmp.name).as_posix()],
                     "status": "approved", "commercial_use": True, "monetization": True}}
        key = Path(clip).resolve().as_posix()
        self.assertTrue(reg(src, {key: {"source": "t", "sha256": sha}}).rights(clip, "gameplay").production_ok)
        with open(clip, "ab") as f:
            f.write(b"tampered")
        r = reg(src, {key: {"source": "t", "sha256": sha}}).rights(clip, "gameplay")
        self.assertFalse(r.production_ok)
        self.assertIn("sha256 mismatch", " ".join(r.reasons))


class ObsoleteAudioTests(unittest.TestCase):
    def test_old_beep_audio_is_never_selected(self):
        from src.sample_assets import OBSOLETE_NAMES
        from src.video_editor import _audio_files

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / config.SAMPLE_SUBDIR
            d.mkdir()
            for n in OBSOLETE_NAMES:
                (d / n).write_bytes(b"x")
            (d / "whoosh_transition_sample.wav").write_bytes(b"x")
            names = {p.name for p in _audio_files(Path(tmp))}
            self.assertEqual(names, {"whoosh_transition_sample.wav"})
            self.assertTrue(all((d / n).exists() for n in OBSOLETE_NAMES))   # disabled, not deleted
