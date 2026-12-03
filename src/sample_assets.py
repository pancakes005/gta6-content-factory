"""Generates clearly-labelled PLACEHOLDER assets for testing the pipeline.

* Gameplay placeholders are abstract animated gradients stamped with
  "SAMPLE PLACEHOLDER - NOT GAMEPLAY". They are NOT fake GTA footage and are
  ignored automatically as soon as real clips exist in assets/gameplay.
* Test sound effects are noise-based and synthesised with FFmpeg (no tones).
  No background music is generated.
* Everything here is TEST-ONLY: the rights registry flags _samples/ as
  "test_only" and production runs reject it.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import config
from src.asset_registry import record_placeholder
from src.utils import FactoryError, log, run_ffmpeg

CLIPS = [
    # name, colour A, colour B, label
    ("night_city", "0x0b1033", "0xff2e88", "NIGHT CITY"),
    ("beach_sunset", "0xff7b00", "0x5a189a", "BEACH SUNSET"),
    ("swamp_nature_fog", "0x0b3d2e", "0x8fa37a", "SWAMP"),
    ("police_chase_highway", "0x0033ff", "0xff0022", "CHASE"),
    ("club_crowd_night", "0x7a00ff", "0x00e5ff", "CLUB"),
    ("boat_keys_aerial", "0x00b4d8", "0x03045e", "KEYS"),
    ("prison_interior_rain", "0x2b2d42", "0x8d99ae", "PRISON"),
    ("heist_money_car", "0x1b4332", "0xd4af37", "HEIST"),
]


PLACEHOLDER_LABEL = "SAMPLE PLACEHOLDER - NOT GAMEPLAY"
REPLACE_HINT = "replace with your own licensed footage"
TIMECODE = "%{pts:hms}"   # drawtext expansion: running clip time (needs expansion=normal)


def _write_text(path: Path, text: str) -> None:
    """UTF-8, no BOM, no trailing newline (a newline would render as an extra line)."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _drawtext(textfile: str, *, size: int, color: str, x: str, y: str,
              expansion: str = "none", extra: str = "") -> str:
    # Only plain relative file names appear in the filtergraph - no drive letters,
    # backslashes, spaces, quotes or colons - so the same string is valid on
    # Windows, macOS and Linux without any filtergraph escaping.
    return (f"drawtext=fontfile=font.otf:textfile={textfile}:expansion={expansion}:"
            f"fontcolor={color}:fontsize={size}:x={x}:y={y}{extra}")


def make_sample_gameplay(force: bool = False, seconds: int = 24) -> list[Path]:
    out_dir = config.GAMEPLAY_DIR / config.SAMPLE_SUBDIR
    out_dir.mkdir(parents=True, exist_ok=True)
    font_src = config.FONTS_DIR / "Montserrat-Black.otf"
    if not font_src.is_file():
        raise FactoryError(f"Font not found: {font_src} (it ships with the project in assets/fonts).")
    todo = [(i, c) for i, c in enumerate(CLIPS)
            if force or not (out_dir / f"{c[0]}_sample.mp4").exists()]
    if not todo:
        return []

    made = []
    # FFmpeg runs inside a scratch folder holding a copy of the font and the
    # overlay texts, so drawtext only ever sees short relative names. This
    # avoids the Windows failure where "C:\..." in fontfile= is split at the
    # drive-letter colon by the filtergraph parser.
    with tempfile.TemporaryDirectory(prefix="gta6_samples_") as tmp:
        work = Path(tmp)
        shutil.copyfile(font_src, work / "font.otf")
        _write_text(work / "placeholder.txt", PLACEHOLDER_LABEL)
        _write_text(work / "hint.txt", REPLACE_HINT)
        _write_text(work / "timecode.txt", TIMECODE)

        for i, (name, c0, c1, label) in todo:
            out = (out_dir / f"{name}_sample.mp4").resolve()
            _write_text(work / f"label_{i}.txt", label)
            src = (f"gradients=s=1280x720:r=30:d={seconds}:c0={c0}:c1={c1}:"
                   f"x0=0:y0=0:x1=1280:y1=720:speed=0.012:seed={i + 1}")
            vf = ",".join([
                # moving shapes so cuts/zooms/pans are visible
                f"drawbox=x='mod(t*150+{i * 200},1400)-120':y=430:w=120:h=60:color=white@0.35:t=fill",
                f"drawbox=x='1280-mod(t*95+{i * 110},1400)':y=200:w=40:h=40:color=black@0.45:t=fill",
                _drawtext("placeholder.txt", size=40, color="white@0.85", x="(w-tw)/2", y="h*0.40",
                          extra=":box=1:boxcolor=black@0.45:boxborderw=18"),
                _drawtext(f"label_{i}.txt", size=76, color="white@0.9", x="(w-tw)/2", y="h*0.52"),
                _drawtext("hint.txt", size=28, color="white@0.7", x="(w-tw)/2", y="h*0.68"),
                _drawtext("timecode.txt", size=26, color="white@0.6", x="28", y="28", expansion="normal"),
            ])
            run_ffmpeg(["-y", "-f", "lavfi", "-i", src, "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "28", "-pix_fmt", "yuv420p", "-metadata", f"comment={config.PLACEHOLDER_TAG}",
                        str(out)], desc=f"sample {name}", cwd=work)
            if not out.is_file() or out.stat().st_size == 0:
                raise FactoryError(f"FFmpeg did not create {out}")
            record_placeholder(out)   # recognised even if later renamed/copied elsewhere
            made.append(out)
    return made


# No synthesized music any more: the old sine-wave "music" (and its 1174 Hz ping) sounded
# like a beep. Test renders, like production, are a clean master without background music.
# Test SFX are noise-based only - no pure tones (the 900 Hz square-wave "glitch" and the
# sine-sweep "riser" were whistles/beeps). They live in _samples/ and are TEST-ONLY.
SFX = {
    "impact_boom_sample.wav": ("0.9*sin(2*PI*(70-45*t)*t)*exp(-3.5*t)+0.45*(random(0)-0.5)*exp(-18*t)",
                               1.6, "lowpass=f=900,aecho=0.8:0.5:60:0.3"),
    "whoosh_transition_sample.wav": ("0.5*(random(0)-0.5)*sin(PI*t/0.55)", 0.55,
                                     "bandpass=f=1400:w=1800,highpass=f=300"),
    "riser_noise_sample.wav": ("0.35*(random(0)-0.5)*pow(t/3,2)", 3.0,
                               "bandpass=f=2500:w=3000,highpass=f=400,aecho=0.8:0.6:80:0.3"),
}

# Files generated by earlier versions that contain the beep/whistle tones. They are DISABLED,
# not deleted: the renderer never selects them (see video_editor._audio_files) and, being in
# _samples/, the rights registry flags them test_only. You may delete them yourself.
OBSOLETE = {
    "music": ("dark_ambient_sample.mp3", "tense_suspense_sample.mp3", "hype_trap_beat_sample.mp3"),
    "sfx": ("glitch_static_sample.wav", "riser_tension_sample.wav"),
}
OBSOLETE_NAMES = frozenset(OBSOLETE["music"] + OBSOLETE["sfx"])


def obsolete_samples_present() -> list[Path]:
    found = []
    for folder, names in ((config.MUSIC_DIR, OBSOLETE["music"]), (config.SFX_DIR, OBSOLETE["sfx"])):
        found += [folder / config.SAMPLE_SUBDIR / n for n in names if (folder / config.SAMPLE_SUBDIR / n).is_file()]
    return found


def make_sample_audio(force: bool = False) -> list[Path]:
    """Noise-based TEST sound effects (never used in production)."""
    old = obsolete_samples_present()
    if old:
        log.info("%d old generated test-audio file(s) with beep/whistle tones are disabled (never used; "
                 "not deleted): %s", len(old), ", ".join(f.name for f in old))
    made = []
    sdir = config.SFX_DIR / config.SAMPLE_SUBDIR
    sdir.mkdir(parents=True, exist_ok=True)
    for name, (expr, dur, post) in SFX.items():
        out = sdir / name
        if out.exists() and not force:
            continue
        run_ffmpeg(["-y", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d={dur}",
                    "-af", f"{post},alimiter=limit=0.95", "-ac", "2",
                    "-metadata", f"comment={config.PLACEHOLDER_TAG}", str(out)], desc=f"sfx {name}")
        record_placeholder(out)
        made.append(out)
    return made


def ensure_samples(force: bool = False) -> None:
    v = make_sample_gameplay(force)
    a = make_sample_audio(force)
    if v or a:
        log.info("Created %d placeholder clips and %d audio samples (in '%s' sub-folders).",
                 len(v), len(a), config.SAMPLE_SUBDIR)
