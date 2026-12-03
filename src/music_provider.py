"""Background-music providers.

Default is "none": the factory exports a CLEAN MASTER (voiceover + licensed SFX,
no background music). Music from TikTok's Commercial Music Library is added in
the TikTok editor when publishing.

To plug in a properly licensed music service later, subclass `MusicProvider`,
return a local file plus its rights/credit information from `choose()`, and add
it to PROVIDERS (or call `register_provider`). The renderer only needs a local
audio file; licence checks and credits flow through `MusicTrack`.

Select with FACTORY_MUSIC_PROVIDER=none|local in .env.
"""
from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field
from pathlib import Path

import config
from src.utils import FactoryError, log

MOOD_WORDS = {"dark": ("dark", "horror", "ominous", "sinister"),
              "mysterious": ("myster", "ambient", "suspense", "eerie"),
              "tense": ("tense", "tension", "suspense", "thriller"),
              "hype": ("hype", "trap", "epic", "energy", "beat")}


@dataclass
class MusicTrack:
    path: str
    title: str = ""
    start: float = 0.0                 # offset into the track
    gain_db: float = config.MUSIC_VOLUME_DB
    provider: str = ""
    credit: str | None = None
    licence: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class MusicProvider:
    name = "base"

    def choose(self, mood: str, duration: float, rng: random.Random, production: bool) -> MusicTrack | None:
        raise NotImplementedError


class NoMusic(MusicProvider):
    """Clean master: no background music (default)."""
    name = "none"

    def choose(self, mood, duration, rng, production):
        return None


class LocalLicensedMusic(MusicProvider):
    """Tracks in assets/music/. In production only tracks individually APPROVED in the
    rights registry are eligible. Generated placeholders (_samples) are never used."""
    name = "local"

    def choose(self, mood, duration, rng, production):
        from src.asset_registry import get_registry

        rights = [r for r in get_registry().scan("music") if r.source_id != "_placeholder"]
        if production:
            rights = [r for r in rights if r.production_ok]
        if not rights:
            log.warning("  music provider 'local': no %smusic tracks - rendering without music",
                        "approved " if production else "")
            return None
        words = MOOD_WORDS.get(mood, ())
        matching = [r for r in rights if any(w in Path(r.path).name.lower() for w in words)]
        r = rng.choice(matching or rights)
        return MusicTrack(path=r.path, title=Path(r.path).stem, provider=self.name, credit=r.credit,
                          licence={"source": r.source_id, "status": r.status, "license": r.license,
                                   "url": r.asset_url})


PROVIDERS: dict[str, type[MusicProvider]] = {"none": NoMusic, "local": LocalLicensedMusic}


def register_provider(cls: type[MusicProvider]) -> None:
    PROVIDERS[cls.name] = cls


def get_provider(name: str | None = None) -> MusicProvider:
    name = (name or config.MUSIC_PROVIDER or "none").lower()
    if name not in PROVIDERS:
        raise FactoryError(f"Unknown FACTORY_MUSIC_PROVIDER={name!r}. Available: {', '.join(PROVIDERS)}")
    return PROVIDERS[name]()
