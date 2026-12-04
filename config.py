"""Central configuration for GTA6 CONTENT FACTORY.

Every tunable lives here. Secrets are read from environment variables (or a
local `.env` file) and are never hardcoded.
"""
from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv is optional at import time
    load_dotenv = None

ROOT = Path(__file__).resolve().parent
if load_dotenv is not None:
    load_dotenv(ROOT / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    value = _env(name, "1" if default else "0").lower()
    return value in {"1", "true", "yes", "on"}


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------
ASSETS_DIR = ROOT / "assets"
GAMEPLAY_DIR = ASSETS_DIR / "gameplay"
MUSIC_DIR = ASSETS_DIR / "music"
SFX_DIR = ASSETS_DIR / "sound_effects"
FONTS_DIR = ASSETS_DIR / "fonts"
GRAPHICS_DIR = ASSETS_DIR / "graphics"           # licensed overlays / templates (e.g. GTA Town, CC BY 4.0)
LICENSES_DIR = ASSETS_DIR / "licenses"
SOURCES_FILE = LICENSES_DIR / "sources.json"     # rights registry: every asset gets a rights flag
PERMISSION_DOCS_DIR = LICENSES_DIR / "documents" # signed permissions / licence PDFs (git-ignored)

OUTPUT_DIR = ROOT / "output"
VIDEOS_DIR = OUTPUT_DIR / "videos"
SCRIPTS_DIR = OUTPUT_DIR / "scripts"
CAPTIONS_DIR = OUTPUT_DIR / "captions"
BATCHES_DIR = OUTPUT_DIR / "batches"      # resumable batch state files
WORK_DIR = OUTPUT_DIR / ".work"           # intermediate render files
LOGS_DIR = OUTPUT_DIR / "logs"
CACHE_DIR = OUTPUT_DIR / ".cache"                       # file facts (size/mtime/sha256/tags)
PLACEHOLDER_HASHES_FILE = CACHE_DIR / "placeholder_hashes.json"   # every placeholder ever generated
PLACEHOLDER_TAG = "GTA6_FACTORY_PLACEHOLDER"            # metadata marker written into generated samples
# Test / mock renders are isolated from production: they never go to output/videos.
TEST_OUTPUT_DIR = OUTPUT_DIR / "test"
TEST_VIDEOS_DIR = TEST_OUTPUT_DIR / "videos"
TEST_SCRIPTS_DIR = TEST_OUTPUT_DIR / "scripts"
TEST_CAPTIONS_DIR = TEST_OUTPUT_DIR / "captions"
HISTORY_FILE = SCRIPTS_DIR / "_history.json"            # duplicate guard
MOCK_HISTORY_FILE = SCRIPTS_DIR / "_history_mock.json"  # duplicate guard (mock)

# Sample (placeholder) assets are generated here when the library is empty.
SAMPLE_SUBDIR = "_samples"

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}

# --------------------------------------------------------------------------
# Video specification
# --------------------------------------------------------------------------
WIDTH = 1080
HEIGHT = 1920
FPS = 30
MIN_DURATION = 30.0
MAX_DURATION = 45.0
TAIL_SECONDS = 1.2            # breathing room after the last spoken word
VIDEO_CRF = _env_int("VIDEO_CRF", 20)
VIDEO_PRESET = _env("VIDEO_PRESET", "medium")
VIDEO_MAXRATE = _env("VIDEO_MAXRATE", "10M")   # TikTok-friendly bitrate cap
VIDEO_BUFSIZE = "20M"
SEGMENT_PRESET = "veryfast"   # intermediates are re-encoded once more anyway
AUDIO_BITRATE = "192k"
TARGET_LUFS = -14.0           # TikTok-friendly loudness

# Dynamic cuts: seconds per gameplay shot
HOOK_SHOT_RANGE = (1.4, 2.2)  # fast cuts during the hook
SHOT_RANGE = (2.2, 3.8)
ZOOM_AMOUNT = 0.12            # max 12 % push-in / pull-out per shot
ZOOM_SUPERSAMPLE = _env_float("ZOOM_SUPERSAMPLE", 1.5)  # reduces zoom jitter

# --------------------------------------------------------------------------
# Script rules
# --------------------------------------------------------------------------
TARGET_WORDS = (80, 105)      # ~30-45 s at a relaxed conversational pace incl. natural pauses
HOOK_MAX_WORDS = 14
IDEA_POOL_MIN = 10            # always brainstorm at least 10 ideas
DUPLICATE_TITLE_SIMILARITY = 0.80
DUPLICATE_TEXT_SIMILARITY = 0.30

# --------------------------------------------------------------------------
# Claude (script generation)
# --------------------------------------------------------------------------
CLAUDE_MODEL = _env("FACTORY_CLAUDE_MODEL", "claude-opus-5-5")
CLAUDE_EFFORT = _env("FACTORY_CLAUDE_EFFORT", "high")          # low|medium|high|xhigh|max
CLAUDE_USE_FALLBACKS = _env_bool("FACTORY_CLAUDE_USE_FALLBACKS", True)
CLAUDE_MAX_TOKENS = 16000

# --------------------------------------------------------------------------
# Voice engine
# --------------------------------------------------------------------------
# Free/local-first default: Piper. Set FACTORY_VOICE_ENGINE=elevenlabs only if
# the user explicitly opts into paid API usage.
VOICE_ENGINE = _env("FACTORY_VOICE_ENGINE", "piper").lower()
if VOICE_ENGINE not in {"piper", "elevenlabs"}:
    VOICE_ENGINE = "piper"

# --------------------------------------------------------------------------
# ElevenLabs (optional paid voice)
# --------------------------------------------------------------------------
# Voice direction: young (20-25) American male gamer talking to friends -
# friendly, relaxed, confident, slightly energetic. Pick the voice in .env:
#   FACTORY_VOICE_ID=<id>      (find one with `python main.py --list-voices`)
# No voice ID is hardcoded. ELEVENLABS_VOICE_ID is still honoured as a legacy name.
VOICE_ID = _env("FACTORY_VOICE_ID") or _env("ELEVENLABS_VOICE_ID")
ELEVENLABS_VOICE_ID = VOICE_ID  # backwards-compatible alias
ELEVENLABS_MODEL_ID = _env("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")
# Delivery tuned for a natural conversational read (not a narrator, not a hype voice):
#   stability   lower = more expressive variation; ~0.40 keeps it lively but consistent
#   similarity  how closely to stick to the voice's timbre
#   style       style exaggeration; 0.30-0.40 = expressive on shocking lines without overacting
#   speed       1.0 = the voice's natural medium pace
ELEVENLABS_STABILITY = _env_float("ELEVENLABS_STABILITY", 0.40)
ELEVENLABS_SIMILARITY = _env_float("ELEVENLABS_SIMILARITY", 0.75)
ELEVENLABS_STYLE = _env_float("ELEVENLABS_STYLE", 0.35)
ELEVENLABS_SPEED = _env_float("ELEVENLABS_SPEED", 1.00)
ELEVENLABS_SPEAKER_BOOST = _env_bool("ELEVENLABS_SPEAKER_BOOST", True)
ELEVENLABS_MAX_SPEED = _env_float("ELEVENLABS_MAX_SPEED", 1.10)  # ceiling when a read runs long
_seed = _env("ELEVENLABS_SEED")
ELEVENLABS_SEED = int(_seed) if _seed.isdigit() else None        # optional: more repeatable takes
MAX_ATEMPO = 1.08             # last-resort time-stretch; more starts to sound rushed
# Offline tests with no ElevenLabs key and no espeak-ng: allow a SILENT placeholder track
# (clearly flagged in the log, manifest and summary). Set false to fail instead.
ALLOW_SILENT_VOICE = _env_bool("FACTORY_ALLOW_SILENT_VOICE", True)
# Offline voice (no ElevenLabs in use): auto = Piper if set up, else espeak-ng, else a flagged
# SILENT track; piper / espeak = require that engine (error if unavailable); silent = always
# the flagged silent track.
OFFLINE_VOICE = _env("FACTORY_OFFLINE_VOICE", "auto").lower()
MIN_SPEECH_DBFS = -45.0       # audio quieter than this everywhere is treated as "no speech"
OFFLINE_VOICE_MODES = ("auto", "piper", "espeak", "silent")
# Piper (local neural TTS, run as `python -m piper` with this interpreter). Relative paths are
# resolved from the project folder; the model's config must sit next to it as <model>.json.
PIPER_MODEL = _env("FACTORY_PIPER_MODEL", "assets/voices/piper/en_US-libritts_r-medium.onnx")
PIPER_SPEAKER = _env("FACTORY_PIPER_SPEAKER", "0")
PIPER_TIMEOUT = 600           # seconds per narration


def piper_model_path() -> Path:
    """FACTORY_PIPER_MODEL as an absolute path (relative to the project folder; \\ or / both work)."""
    raw = (PIPER_MODEL or "").strip().strip('"')
    p = Path(raw.replace("\\", "/")) if os.name != "nt" else Path(raw)
    return p if p.is_absolute() else (ROOT / p)



# --------------------------------------------------------------------------
# Whisper (subtitle sync)
# --------------------------------------------------------------------------
WHISPER_MODEL = _env("WHISPER_MODEL", "base.en")
WHISPER_DEVICE = _env("WHISPER_DEVICE", "cpu")
WHISPER_COMPUTE_TYPE = _env("WHISPER_COMPUTE_TYPE", "int8")

# --------------------------------------------------------------------------
# Subtitles / overlays
# --------------------------------------------------------------------------
SUB_FONT = "Montserrat Black"
SUB_FONT_SIZE = 100
SUB_MAX_WORDS = 3
SUB_MAX_CHARS = 15
SUB_Y = 1180                  # clear of TikTok's bottom UI
COLOR_TEXT = "FFFFFF"
COLOR_ACTIVE = "FFE14D"       # word currently spoken
COLOR_HIGHLIGHT = "FF3B3B"    # important keywords
DISCLAIMER_TEXT = "FAN THEORY  •  NOT CONFIRMED"

# --------------------------------------------------------------------------
# Audio mix
# --------------------------------------------------------------------------
MUSIC_VOLUME_DB = _env_float("MUSIC_VOLUME_DB", -17.0)
SFX_VOLUME_DB = _env_float("SFX_VOLUME_DB", -9.0)
VOICE_VOLUME_DB = 0.0

# Background music. Default: NONE -> a clean master (voice + licensed SFX); add TikTok
# Commercial Music Library music when publishing. "local" uses only music files that
# are individually approved in assets/licenses/sources.json.
MUSIC_PROVIDER = _env("FACTORY_MUSIC_PROVIDER", "none").lower()
MAX_WHOOSHES = _env_int("FACTORY_MAX_WHOOSHES", 6)   # per video; avoids repetitive transitions

# --------------------------------------------------------------------------
# Rights / production rules
# --------------------------------------------------------------------------
# Production = real Claude scripts + ElevenLabs voice + only APPROVED assets.
# Monetized production additionally requires every asset to allow monetization.
MONETIZED = _env_bool("FACTORY_MONETIZED", True)
MIN_AUTHORIZED_CLIPS = _env_int("FACTORY_MIN_AUTHORIZED_CLIPS", 4)
MIN_AUTHORIZED_FOOTAGE_SECONDS = _env_float("FACTORY_MIN_AUTHORIZED_SECONDS", 90.0)
# Optional licensed overlay / template (transparent PNG, scaled to 1080x1920), e.g.
# assets/graphics/gtatown/frame.png. Must be approved in the rights registry.
OVERLAY_GRAPHIC = _env("FACTORY_OVERLAY")
ONSCREEN_CREDITS = _env_bool("FACTORY_ONSCREEN_CREDITS", True)
CREDIT_SECONDS = 3.5          # on-screen credit shown at the end of the video

# --------------------------------------------------------------------------
# Batch behaviour
# --------------------------------------------------------------------------
MAX_ATTEMPTS_PER_VIDEO = 3
API_RETRIES = 3
KEEP_WORK_FILES = _env_bool("KEEP_WORK_FILES", False)
FORCE_MOCK = _env_bool("FORCE_MOCK", False)


def has_anthropic_credentials() -> bool:
    """True if the Anthropic SDK can find credentials.

    The SDK resolves ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or a profile
    created by `ant auth login`, so check all three.
    """
    if _env("ANTHROPIC_API_KEY") or _env("ANTHROPIC_AUTH_TOKEN"):
        return True
    if _env("ANTHROPIC_PROFILE"):
        return True
    return (Path.home() / ".config" / "anthropic").exists()


def has_elevenlabs_key() -> bool:
    return bool(_env("ELEVENLABS_API_KEY"))


def ensure_dirs() -> None:
    for d in (GAMEPLAY_DIR, MUSIC_DIR, SFX_DIR, FONTS_DIR, GRAPHICS_DIR, LICENSES_DIR, VIDEOS_DIR,
              SCRIPTS_DIR, CAPTIONS_DIR, BATCHES_DIR, WORK_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)
