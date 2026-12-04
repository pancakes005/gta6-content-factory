"""Batch orchestration: runs the 12-step pipeline for N videos with
persistent, resumable state.

State lives in output/batches/<batch_id>.json and is saved after every
stage of every video, so an interrupted batch (Ctrl+C, crash, API outage)
continues exactly where it stopped with `python main.py --resume`.
"""
from __future__ import annotations

import datetime as dt
import os
import random
import shutil
import time
from pathlib import Path

from tqdm import tqdm

import config
from src.asset_registry import collect_credits, get_registry, rights_for_render
from src.footage_selector import FootageLibrary, FootageSelector, plan_to_dicts
from src.script_generator import ScriptGenerator, build_caption, narration_text
from src.subtitle_generator import build_overlay_ass, generate_subtitles, script_words
from src.utils import (FactoryError, FatalError, atomic_write_text, log, read_json, safe_move,
                       slugify, unique_path, write_json)
from src.video_editor import compose_final, extract_cover, plan_audio, render_shots, verify_output
from src.voice_generator import generate_voice, script_tts_text

STAGES = ["script", "voice", "subtitles", "footage", "render", "caption"]


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
class BatchState:
    def __init__(self, data: dict) -> None:
        self.data = data

    @property
    def id(self) -> str:
        return self.data["batch_id"]

    @property
    def path(self) -> Path:
        return config.BATCHES_DIR / f"{self.id}.json"

    @property
    def mode(self) -> str:
        """"production" (real Claude + ElevenLabs + approved assets only) or "test".
        Batches created before modes existed are classified from their mock flags."""
        m = self.data.get("mode")
        if m not in ("production", "test"):
            m = "test" if (self.data.get("llm_mock") or self.data.get("voice_mock")) else "production"
            self.data["mode"] = m
        return m

    @property
    def production(self) -> bool:
        return self.mode == "production"

    def output_dirs(self) -> tuple[Path, Path, Path]:
        """(videos, scripts, captions) for this batch. Test renders never touch output/videos."""
        if self.production:
            base = (config.VIDEOS_DIR, config.SCRIPTS_DIR, config.CAPTIONS_DIR)
        else:
            base = (config.TEST_VIDEOS_DIR, config.TEST_SCRIPTS_DIR, config.TEST_CAPTIONS_DIR)
        return tuple(d / self.id for d in base)  # type: ignore[return-value]

    def save(self) -> None:
        self.data["updated"] = dt.datetime.now().isoformat(timespec="seconds")
        write_json(self.path, self.data)

    @classmethod
    def create(cls, count: int, llm_mock: bool, voice_mock: bool, seed: int) -> "BatchState":
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        batch_id = f"batch_{stamp}"
        n = 2
        while ((config.BATCHES_DIR / f"{batch_id}.json").exists() or (config.VIDEOS_DIR / batch_id).exists()
               or (config.TEST_VIDEOS_DIR / batch_id).exists()):
            batch_id = f"batch_{stamp}_{n}"
            n += 1
        return cls({"batch_id": batch_id, "created": dt.datetime.now().isoformat(timespec="seconds"),
                    "count": count, "llm_mock": llm_mock, "voice_mock": voice_mock, "seed": seed,
                    "mode": "test" if (llm_mock or voice_mock) else "production",
                    "monetized": config.MONETIZED,
                    "status": "planning", "ideas_ranked": [], "videos": []})

    @classmethod
    def load(cls, batch_id: str) -> "BatchState":
        data = read_json(config.BATCHES_DIR / f"{batch_id}.json")
        if not data:
            raise FactoryError(f"Batch '{batch_id}' not found in {config.BATCHES_DIR}")
        return cls(data)

    @staticmethod
    def latest_unfinished() -> str | None:
        files = sorted(config.BATCHES_DIR.glob("batch_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for f in files:
            d = read_json(f, {})
            if d and d.get("status") != "complete":
                return d["batch_id"]
        return None

    @staticmethod
    def list_all() -> list[dict]:
        out = []
        for f in sorted(config.BATCHES_DIR.glob("batch_*.json")):
            d = read_json(f, {})
            if d:
                vids = d.get("videos", [])
                out.append({"id": d["batch_id"], "status": d.get("status"), "count": d.get("count"),
                            "done": sum(v["status"] == "done" for v in vids),
                            "failed": sum(v["status"] == "failed" for v in vids),
                            "mock": d.get("llm_mock"), "updated": d.get("updated"),
                            "mode": BatchState(d).mode})
        return out


class BatchLock:
    """Prevents two processes from working on the same batch."""

    def __init__(self, batch_id: str) -> None:
        self.path = config.BATCHES_DIR / f"{batch_id}.lock"

    def __enter__(self):
        if self.path.exists():
            try:
                pid = int(self.path.read_text(encoding="utf-8").strip())
                os.kill(pid, 0)
                raise FactoryError(f"Batch is already running in process {pid} ({self.path}).")
            except (ValueError, ProcessLookupError, PermissionError):
                pass  # stale lock
        self.path.write_text(str(os.getpid()), encoding="utf-8")
        return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------
class BatchRunner:
    def __init__(self, state: BatchState, keep_work: bool = config.KEEP_WORK_FILES,
                 use_whisper: bool = True) -> None:
        self.state = state
        self.keep_work = keep_work
        self.use_whisper = use_whisper
        self.rng = random.Random(state.data["seed"])
        self.production = state.production
        get_registry(reload=True)
        self.library = FootageLibrary(production=self.production).scan()
        if self.production:
            problem = self.library.production_problem()
            if problem:
                raise FatalError(problem)
            for rel, reasons in self.library.rejected:
                log.debug("  not authorized for production: %s (%s)", rel, "; ".join(reasons))
            log.info("PRODUCTION batch (%s): only rights-approved assets are used.",
                     "monetized" if config.MONETIZED else "non-monetized")
        else:
            log.warning("⚠  TEST batch: output is isolated in %s and stamped TEST RENDER - not for publishing.",
                        config.TEST_OUTPUT_DIR)
            if self.library.using_samples:
                log.warning("⚠  Using PLACEHOLDER sample footage (test only).")
        self.graphic = self._resolve_graphic()
        self.scripts = ScriptGenerator(mock=state.data["llm_mock"], seed=state.data["seed"])
        self.selector = FootageSelector(self.library, seed=state.data["seed"])
        log.info("Footage library: %d clips, %.0f s total", len(self.library.clips), self.library.total_seconds)

        bid = state.id
        self.video_dir, self.script_dir, self.caption_dir = state.output_dirs()
        self.work_root = config.WORK_DIR / bid
        for d in (self.video_dir, self.script_dir, self.caption_dir, self.work_root):
            d.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------------
    def run(self) -> dict:
        st = self.state
        with BatchLock(st.id):
            if not st.data["videos"]:
                self._plan()
            # Shots from already-planned videos count as "used" so new ones differ.
            for v in st.data["videos"]:
                if v["stages"].get("footage"):
                    self.selector.register_used(v["stages"]["footage"]["shots"])

            st.data["status"] = "running"
            st.save()
            todo = [v for v in st.data["videos"] if v["status"] != "done"]
            done_before = len(st.data["videos"]) - len(todo)
            if done_before:
                log.info("Resuming %s: %d/%d videos already complete", st.id, done_before, len(st.data["videos"]))

            bar = tqdm(total=len(st.data["videos"]), initial=done_before, desc="BATCH", unit="video",
                       position=0, bar_format="{desc:<22} {percentage:3.0f}%|{bar}| {n}/{total} videos "
                                              "[{elapsed}<{remaining}]")
            try:
                for v in todo:
                    self._run_video_with_retries(v)
                    bar.update(1 if v["status"] == "done" else 0)
            finally:
                bar.close()
                vids = st.data["videos"]
                st.data["status"] = "complete" if all(v["status"] == "done" for v in vids) else "partial"
                st.save()
                self._write_manifest()
                if not self.keep_work and self.work_root.exists() and not any(self.work_root.iterdir()):
                    self.work_root.rmdir()
        return st.data

    # ---------------------------------------------------------------------
    def _plan(self) -> None:
        st = self.state
        log.info("━━ Planning batch %s (%d videos, %s) ━━", st.id, st.data["count"],
                 "MOCK content" if st.data["llm_mock"] else f"Claude {config.CLAUDE_MODEL}")
        selected = self.scripts.plan_ideas(st.data["count"])
        st.data["ideas_ranked"] = self.scripts.last_ranked
        write_json(self.script_dir / "_ideas_ranked.json", self.scripts.last_ranked)
        for i, idea in enumerate(selected, 1):
            st.data["videos"].append({
                "index": i, "id": f"{st.id}-{i:02d}", "slug": f"{i:02d}_{slugify(idea['title'])}",
                "idea": idea, "status": "pending", "attempts": 0, "error": None,
                "stages": {s: None for s in STAGES}, "outputs": {},
            })
            log.info("  %2d. [%.1f] %s  (%s)", i, idea["viral_score"], idea["title"], idea["category"])
        st.save()

    def _run_video_with_retries(self, v: dict) -> None:
        label = f"[{v['index']:02d}/{len(self.state.data['videos']):02d}]"
        log.info("━━ %s %s ━━", label, v["idea"]["title"])
        while True:
            v["attempts"] += 1
            started = time.time()
            try:
                self._run_video(v, label)
                v["status"], v["error"] = "done", None
                self.state.save()
                log.info("%s ✓ done in %.0fs → %s", label, time.time() - started, v["outputs"]["video"])
                if not self.keep_work:
                    shutil.rmtree(self.work_root / v["slug"], ignore_errors=True)
                return
            except FatalError:
                v["status"], v["error"] = "failed", "fatal error - see log"
                self.state.save()
                raise
            except KeyboardInterrupt:
                v["status"] = "interrupted"
                self.state.save()
                raise
            except Exception as exc:  # noqa: BLE001 - record and continue with the next video
                v["error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
                log.error("%s ✗ attempt %d failed: %s", label, v["attempts"], v["error"])
                log.debug("traceback", exc_info=True)
                # A failed render may leave a partial file; force that stage to redo.
                v["stages"]["render"] = None
                if v["attempts"] >= config.MAX_ATTEMPTS_PER_VIDEO:
                    v["status"] = "failed"
                    self.state.save()
                    log.error("%s giving up for now (resume later to retry)", label)
                    return
                self.state.save()

    # ---------------------------------------------------------------------
    def _run_video(self, v: dict, label: str) -> None:
        st, s = self.state, v["stages"]
        work = self.work_root / v["slug"]
        work.mkdir(parents=True, exist_ok=True)
        v["status"] = "running"

        # 4-5. Script + hook ---------------------------------------------
        if not s["script"]:
            script = self.scripts.write_script(v["idea"])
            text = narration_text(script)
            jpath = unique_path(self.script_dir / f"{v['slug']}.json")
            write_json(jpath, {"idea": v["idea"], **script, "narration": text,
                               "word_count": len(text.split())})
            tpath = unique_path(self.script_dir / f"{v['slug']}.txt")
            atomic_write_text(tpath, f"{script['title']}\n{'=' * len(script['title'])}\n\n"
                                     f"HOOK: {script['script']['hook']}\n\n{text}\n")
            self.scripts.record(v["id"], v["idea"], script, st.id)
            s["script"] = {"data": script, "narration": text, "json": str(jpath), "txt": str(tpath)}
            st.save()
            log.info("%s script ✓ %d words, mood=%s | hook: “%s”", label, len(text.split()),
                     script["mood"], script["script"]["hook"])
        script, text = s["script"]["data"], s["script"]["narration"]

        # 6. Voice --------------------------------------------------------
        if self.production and s["voice"] and s["voice"].get("engine") != config.VOICE_ENGINE:
            s["voice"] = None   # regenerate if a saved voice uses a different configured engine
        if not s["voice"] or not Path(s["voice"]["path"]).exists():
            if config.VOICE_ENGINE == "piper":
                from src.voice_generator import piper_problem
                problem = piper_problem()
                if problem:
                    raise FatalError(f"Production needs the local Piper voice model: {problem}")
            s["voice"] = generate_voice(text, work, mock=st.data["voice_mock"],
                                        tts_text=script_tts_text(script))
            s["subtitles"] = s["render"] = None  # dependent stages must follow new audio
            st.save()
            log.info("%s voice ✓ %s%s, %.1fs", label, s["voice"]["engine"],
                     f" ({s['voice']['voice_id']}, speed {s['voice']['speed']})" if s["voice"].get("voice_id") else "",
                     s["voice"]["duration"])
        if self.production and s["voice"]["engine"] != config.VOICE_ENGINE:
            raise FatalError(f"Production voice must use configured engine {config.VOICE_ENGINE!r}, "
                             f"got {s['voice']['engine']!r}.")
        if s["voice"]["engine"] == "silent":
            log.warning("%s voice ⚠ SILENT placeholder track - this video has NO voiceover (test only)", label)
        voice_dur = s["voice"]["duration"]
        duration = round(min(config.MAX_DURATION, max(config.MIN_DURATION, voice_dur + config.TAIL_SECONDS)), 3)

        # 9. Subtitles (Whisper sync) -------------------------------------
        if not s["subtitles"] or not Path(s["subtitles"]["ass"]).exists():
            s["subtitles"] = generate_subtitles(
                narration=text, hook=script["script"]["hook"], title=script["title"],
                highlight=script["highlight_words"], voice_path=Path(s["voice"]["path"]),
                voice_duration=voice_dur, video_duration=duration, work_dir=work,
                use_whisper=self.use_whisper and s["voice"]["engine"] != "silent")  # nothing to hear
            s["render"] = None
            st.save()
            log.info("%s subtitles ✓ %d words, timing=%s, first word at %.2fs", label,
                     s["subtitles"]["words"], s["subtitles"]["method"], s["subtitles"]["first_word_at"] or 0)

        # 7-8. Footage selection + sync -----------------------------------
        if s["footage"] and not self._shots_usable(s["footage"]["shots"]):
            log.warning("%s planned footage is no longer authorized/available - re-planning shots", label)
            s["footage"] = None
        if not s["footage"] or abs(s["footage"]["duration"] - duration) > 0.01:
            shots = self.selector.plan(script["footage_tags"], duration)
            s["footage"] = {"duration": duration, "shots": plan_to_dicts(shots)}
            s["render"] = None
            shutil.rmtree(work / "shots", ignore_errors=True)
            st.save()
            log.info("%s footage ✓ %d shots from %d clips", label, len(shots),
                     len({x.path for x in shots}))

        # 10-11. Render ---------------------------------------------------
        if not s["render"] or not Path(s["render"]["video"]).exists():
            shots = s["footage"]["shots"]
            body = render_shots(shots, script["mood"], work, label)
            timings = read_json(work / "word_timings.json", [])
            n_before = len(script_words(" ".join([script["script"]["hook"], *script["script"]["body"]])))
            outro_start = timings[n_before]["start"] if len(timings) > n_before else None
            tmp_out = work / "final.mp4"
            tmp_out.unlink(missing_ok=True)
            audio = plan_audio(duration=duration, mood=script["mood"], cut_times=[x["cut_time"] for x in shots],
                               outro_start=outro_start, rng=self.rng, production=self.production)
            used = rights_for_render(shots, audio, self.graphic)
            blocked = [r for r in used if not r.production_ok]
            if self.production and blocked:   # defence in depth: never render unauthorized assets
                raise FatalError("Unauthorized asset(s) in a production render: " + "; ".join(
                    f"{r.rel} ({r.reasons[0]})" for r in blocked[:5]))
            overlay = build_overlay_ass(Path(s["subtitles"]["ass"]).parent / "overlay.ass", duration=duration,
                                        credits=collect_credits(used, short=True),
                                        test_label=None if self.production else "TEST RENDER - NOT FOR PUBLISHING")
            mix = compose_final(body=body, voice=Path(s["voice"]["path"]),
                                subtitles=Path(s["subtitles"]["ass"]), duration=duration, audio=audio,
                                out_path=tmp_out, label=label, overlay_ass=overlay, graphic=self.graphic)
            meta = verify_output(tmp_out)
            self._guard_destination(self.video_dir)
            final = safe_move(tmp_out, self.video_dir / f"{v['slug']}.mp4")   # never overwrites
            cover = unique_path(final.with_name(final.stem + "_cover.jpg"))
            extract_cover(final, cover)
            s["render"] = {"video": str(final), "cover": str(cover), **meta, **mix,
                           "mode": st.mode, "credits": collect_credits(used),
                           "assets": [{"path": r.rel, "kind": r.kind, "source": r.source_id, "status": r.status,
                                       "license": r.license, "url": r.asset_url,
                                       "production_ok": r.production_ok} for r in used]}
            st.save()
            log.info("%s render ✓ %dx%d %.0ffps %.1fs %.1fMB (voice: %s, music: %s, %d sfx cues)", label,
                     meta["width"], meta["height"], meta["fps"], meta["duration"], meta["size_mb"],
                     "NONE - silent test track" if s["voice"]["engine"] == "silent" else s["voice"]["engine"],
                     mix["music"], mix["sfx_cues"])

        # 12. Caption + hashtags ------------------------------------------
        if not s["caption"]:
            credits = s["render"].get("credits", [])
            caption = build_caption(script, credits)
            cpath = unique_path(self.caption_dir / f"{v['slug']}.txt")
            atomic_write_text(cpath, caption)
            credits_file = unique_path(self.caption_dir / f"{v['slug']}_credits.txt")
            atomic_write_text(credits_file, self._credits_report(s["render"]))
            srt = unique_path(self.caption_dir / f"{v['slug']}.srt")
            shutil.copyfile(s["subtitles"]["srt"], srt)
            s["caption"] = {"path": str(cpath), "srt": str(srt), "text": caption, "credits": str(credits_file)}
            st.save()
            log.info("%s caption ✓ %s", label, " ".join(script["hashtags"]))

        v["outputs"] = {"video": s["render"]["video"], "cover": s["render"]["cover"],
                        "caption": s["caption"]["path"], "script": s["script"]["json"]}

    # ---------------------------------------------------------------------
    def _resolve_graphic(self) -> Path | None:
        """Optional licensed overlay/template (FACTORY_OVERLAY). Production: must be approved."""
        if not config.OVERLAY_GRAPHIC:
            return None
        g = Path(config.OVERLAY_GRAPHIC)
        g = g if g.is_absolute() else config.ROOT / g
        if not g.is_file():
            raise FatalError(f"FACTORY_OVERLAY file not found: {g}")
        r = get_registry().rights(g, "graphics")
        if self.production and not r.production_ok:
            raise FatalError(f"FACTORY_OVERLAY {r.rel} is not authorized for production: {'; '.join(r.reasons)}")
        log.info("Overlay graphic: %s (%s)", r.rel, r.license or r.status)
        return g

    def _guard_destination(self, folder: Path) -> None:
        """Last line of defence: test renders can never land in output/videos (and vice versa)."""
        in_prod = config.VIDEOS_DIR.resolve() in folder.resolve().parents or folder.resolve() == config.VIDEOS_DIR.resolve()
        if in_prod != self.production:
            raise FatalError(f"Refusing to write a {'production' if self.production else 'TEST'} render to {folder}")

    def _shots_usable(self, shots: list[dict]) -> bool:
        if not all(Path(x["path"]).exists() for x in shots):
            return False
        if not self.production:
            return True
        reg = get_registry()
        return all(reg.rights(x["path"], "gameplay").production_ok for x in shots)

    @staticmethod
    def _credits_report(render: dict) -> str:
        lines = ["CREDITS (paste into the post if the caption is shortened)", ""]
        lines += render.get("credits") or ["(no third-party assets requiring credit)"]
        lines += ["", f"ASSETS USED ({render.get('mode', '?')} render)"]
        for a in render.get("assets", []):
            lines.append(f"- [{a['kind']}] {a['path']} | source={a['source']} | status={a['status']} | "
                         f"license={a['license'] or '-'} | url={a['url'] or '-'}")
        return "\n".join(lines) + "\n"

    # ---------------------------------------------------------------------
    def _write_manifest(self) -> None:
        st = self.state.data
        rows = []
        for v in st["videos"]:
            sc = (v["stages"].get("script") or {}).get("data", {})
            r = v["stages"].get("render") or {}
            rows.append({"index": v["index"], "title": v["idea"]["title"], "status": v["status"],
                         "viral_score": v["idea"].get("viral_score"), "category": v["idea"].get("category"),
                         "hook": (sc.get("script") or {}).get("hook"), "mood": sc.get("mood"),
                         "duration": r.get("duration"),
                         "voice_engine": (v["stages"].get("voice") or {}).get("engine"),
                         "voiceover": bool(v["stages"].get("voice"))
                                      and (v["stages"].get("voice") or {}).get("engine") != "silent",
                         "video": v["outputs"].get("video"),
                         "caption_file": v["outputs"].get("caption"), "error": v["error"],
                         "credits": r.get("credits", []), "assets": r.get("assets", [])})
        write_json(self.video_dir / "manifest.json",
                   {"batch_id": st["batch_id"], "status": st["status"], "mode": self.state.mode,
                    "monetized": st.get("monetized", config.MONETIZED), "llm_mock": st["llm_mock"],
                    "voice_mock": st["voice_mock"], "videos": rows})
