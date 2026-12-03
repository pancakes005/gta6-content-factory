"""Step 7-8: pick gameplay shots from the LOCAL footage library and time them
to the narration.

Only files inside assets/gameplay are ever used. Put footage there that you
recorded yourself or have permission to use.

Tagging (any combination):
  * folder names:   assets/gameplay/night/clip01.mp4      -> tag "night"
  * file names:     beach_sunset_drive.mp4                -> tags beach, sunset, drive
  * tags.json:      {"clip01.mp4": ["chase", "police"]}   -> explicit tags
"""
from __future__ import annotations

import random
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import config
from src.utils import FactoryError, ffprobe_json, log, read_json, write_json

CACHE_FILE = ".library_cache.json"
TAG_SYNONYMS = {
    "jail": "prison", "cops": "police", "cop": "police", "pursuit": "chase", "drive": "car",
    "driving": "car", "vehicle": "car", "ocean": "beach", "sea": "beach", "everglades": "swamp",
    "grassrivers": "swamp", "marsh": "swamp", "dusk": "sunset", "evening": "sunset", "storm": "rain",
    "strip": "club", "nightclub": "club", "party": "club", "freeway": "highway", "road": "highway",
    "drone": "aerial", "helicopter": "aerial", "heli": "aerial", "cash": "money", "robbery": "heist",
    "bank": "heist", "forest": "nature", "park": "nature", "downtown": "city", "vicecity": "city",
    "people": "crowd", "keys": "keys", "island": "keys", "yacht": "boat", "airboat": "boat",
}


@dataclass
class Clip:
    path: str
    duration: float
    width: int
    height: int
    tags: list[str] = field(default_factory=list)
    sample: bool = False
    source: str | None = None        # rights-registry source id


@dataclass
class Shot:
    path: str
    start: float
    duration: float
    zoom: str          # "in" | "out" | "pan_l" | "pan_r"
    flash: bool        # white flash on the cut
    cut_time: float    # where this shot begins on the final timeline
    source: str | None = None   # rights-registry source id (provenance for credits/manifest)


def _tags_from_path(rel: Path) -> set[str]:
    tokens = re.findall(r"[a-z]+", " ".join(rel.parts).lower())
    tags = set()
    for t in tokens:
        if len(t) < 3 or t in {"mp4", "mov", "mkv", "webm", "clip", "gta", "gameplay", "sample", "samples"}:
            continue
        tags.add(TAG_SYNONYMS.get(t, t))
    return tags


class FootageLibrary:
    """production=True keeps ONLY clips the rights registry approves for production
    (never placeholders, never blocked/unreviewed sources). production=False (test/mock
    runs) keeps the old behaviour: real clips, or labelled placeholders if there are none."""

    def __init__(self, root: Path = config.GAMEPLAY_DIR, production: bool = False) -> None:
        self.root = root
        self.production = production
        self.clips: list[Clip] = []
        self.rejected: list[tuple[str, list[str]]] = []   # (relative path, reasons) - production only

    def scan(self) -> "FootageLibrary":
        from src.asset_registry import get_registry

        registry = get_registry()
        cache_path = self.root / CACHE_FILE
        cache: dict = read_json(cache_path, default={}) or {}
        explicit: dict = read_json(self.root / "tags.json", default={}) or {}
        new_cache: dict = {}
        clips: list[Clip] = []
        for f in sorted(self.root.rglob("*")):
            if not f.is_file() or f.suffix.lower() not in config.VIDEO_EXTENSIONS or f.name.startswith("."):
                continue
            rel = f.relative_to(self.root)
            st = f.stat()
            key = f"{rel}|{st.st_size}|{int(st.st_mtime)}"
            meta = cache.get(key)
            if meta is None:
                try:
                    info = ffprobe_json(f)
                    v = next(s for s in info["streams"] if s.get("codec_type") == "video")
                    meta = {"duration": float(info["format"]["duration"]),
                            "width": int(v["width"]), "height": int(v["height"])}
                except Exception as exc:
                    log.warning("  skipping unreadable footage %s (%s)", rel, exc)
                    continue
            new_cache[key] = meta
            tags = _tags_from_path(rel)
            for t in explicit.get(f.name, []) + explicit.get(str(rel), []):
                tags.add(TAG_SYNONYMS.get(t.lower(), t.lower()))
            rights = registry.rights(f, "gameplay")
            if self.production and not rights.production_ok:
                self.rejected.append((rights.rel, rights.reasons))
                continue
            clips.append(Clip(path=str(f), duration=meta["duration"], width=meta["width"],
                              height=meta["height"], tags=sorted(tags),
                              sample=config.SAMPLE_SUBDIR in rel.parts, source=rights.source_id))
        if new_cache != cache:
            write_json(cache_path, new_cache)

        real = [c for c in clips if not c.sample]
        # Test runs: placeholder samples only when no real footage exists. Production: never.
        self.clips = real if (real or self.production) else clips
        return self

    def production_problem(self) -> str | None:
        """Why the authorized library is too small for production, or None."""
        n, secs = len(self.clips), self.total_seconds
        if n >= config.MIN_AUTHORIZED_CLIPS and secs >= config.MIN_AUTHORIZED_FOOTAGE_SECONDS:
            return None
        reasons: dict[str, int] = {}
        for _, rs in self.rejected:
            key = rs[0].split(":")[0] if rs else "?"
            reasons[key] = reasons.get(key, 0) + 1
        why = ", ".join(f"{k}: {v}" for k, v in sorted(reasons.items())) or "no files found"
        return (f"Not enough AUTHORIZED gameplay for production: {n} clip(s), {secs:.0f}s "
                f"(need >= {config.MIN_AUTHORIZED_CLIPS} clips and >= {config.MIN_AUTHORIZED_FOOTAGE_SECONDS:.0f}s). "
                f"Rejected files - {why}. Placeholders and unapproved sources are never used in production. "
                f"Add approved footage (see `python main.py --assets`), or test with --mock.")

    @property
    def using_samples(self) -> bool:
        return bool(self.clips) and all(c.sample for c in self.clips)

    @property
    def total_seconds(self) -> float:
        return sum(c.duration for c in self.clips)


class FootageSelector:
    """Builds a shot list per video. Shared across a batch to spread usage."""

    def __init__(self, library: FootageLibrary, seed: int | None = None) -> None:
        if not library.clips:
            raise FactoryError(f"No gameplay footage found in {library.root}. Add your licensed "
                               "clips there, or run `python main.py --make-samples` for test placeholders.")
        self.lib = library
        self.rng = random.Random(seed)
        self.usage: dict[str, list[tuple[float, float]]] = {}   # path -> used (start, end)

    def register_used(self, shots: list[dict]) -> None:
        """Mark shots from an earlier (resumed) render as used."""
        for s in shots:
            self.usage.setdefault(s["path"], []).append((s["start"], s["start"] + s["duration"]))

    def _score(self, clip: Clip, wanted: set[str], dur: float) -> float:
        if clip.duration < dur + 0.5:
            return -1e9
        overlap = len(wanted & set(clip.tags))
        used = sum(e - s for s, e in self.usage.get(clip.path, []))
        freshness = 1.0 - min(1.0, used / max(clip.duration, 1.0))
        return overlap * 3.0 + freshness * 2.0 + self.rng.random() * 1.5

    def _pick_start(self, clip: Clip, dur: float, avoid: list[tuple[float, float]]) -> float | None:
        margin = min(1.0, max(0.0, (clip.duration - dur) / 4))
        lo, hi = margin, clip.duration - dur - margin
        if hi <= lo:
            return 0.0 if clip.duration >= dur else None
        for _ in range(25):
            s = self.rng.uniform(lo, hi)
            if all(s + dur <= a or s >= b for a, b in avoid):
                return round(s, 3)
        return None

    def plan(self, footage_tags: list[str], total_duration: float) -> list[Shot]:
        wanted = {TAG_SYNONYMS.get(t, t) for t in footage_tags}
        shots: list[Shot] = []
        t = 0.0
        last_path = None
        zooms = ["in", "out", "pan_l", "in", "pan_r", "out"]
        while t < total_duration - 0.05:
            rng = config.HOOK_SHOT_RANGE if t < 2.5 else config.SHOT_RANGE
            dur = self.rng.uniform(*rng)
            remaining = total_duration - t
            if remaining - dur < 1.2:          # don't leave a tiny last shot
                dur = remaining
            dur = round(dur, 3)

            ranked = sorted(self.lib.clips, key=lambda c: self._score(c, wanted, dur), reverse=True)
            chosen = None
            for clip in ranked:
                if clip.duration < dur:
                    continue
                if clip.path == last_path and len(self.lib.clips) > 1:
                    continue
                start = self._pick_start(clip, dur, self.usage.get(clip.path, []))
                if start is None:
                    # all fresh ranges used: allow reuse across videos but not overlap within this video
                    own = [(s.start, s.start + s.duration) for s in shots if s.path == clip.path]
                    start = self._pick_start(clip, dur, own)
                if start is not None:
                    chosen = (clip, start)
                    break
            if chosen is None:
                longest = max(self.lib.clips, key=lambda c: c.duration)
                if longest.duration < 1.0:
                    raise FactoryError("Gameplay clips are too short to build a video.")
                dur = min(dur, longest.duration)
                chosen = (longest, 0.0)

            clip, start = chosen
            shots.append(Shot(path=clip.path, start=start, duration=dur,
                              zoom=zooms[len(shots) % len(zooms)] if len(shots) else "in",
                              flash=len(shots) > 0 and len(shots) % 3 == 0, cut_time=round(t, 3),
                              source=clip.source))
            self.usage.setdefault(clip.path, []).append((start, start + dur))
            last_path = clip.path
            t += dur
        return shots


def plan_to_dicts(shots: list[Shot]) -> list[dict]:
    return [asdict(s) for s in shots]
