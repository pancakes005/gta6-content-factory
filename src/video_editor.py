"""Steps 8-11: cut gameplay to the narration, add zooms, grade, subtitles,
music + sound design, and render the final 1080x1920 / 30 fps MP4.
"""
from __future__ import annotations

import random
import shutil
from pathlib import Path

import config
from src.utils import (FactoryError, ffprobe_json, log, media_duration,
                       run_ffmpeg)

GRADES = {
    "dark": "eq=contrast=1.10:brightness=-0.035:saturation=0.80:gamma=0.95,"
            "colorbalance=bs=0.06:bm=0.03:rh=0.02,vignette=angle=PI/4.2",
    "mysterious": "eq=contrast=1.06:brightness=-0.02:saturation=0.85,"
                  "colorbalance=bs=0.08:gs=0.02:rh=-0.02,vignette=angle=PI/4.6",
    "tense": "eq=contrast=1.12:saturation=0.90,colorbalance=rh=0.05:bs=-0.02,vignette=angle=PI/4.4",
    "hype": "eq=contrast=1.08:saturation=1.18:brightness=0.01,vignette=angle=PI/5",
}

SFX_KINDS = {
    "impact": ("impact", "boom", "hit", "bass", "drop"),
    "whoosh": ("whoosh", "swoosh", "swish", "transition", "swipe"),
    "riser": ("riser", "rise", "build", "tension"),
    "glitch": ("glitch", "static", "click"),
}


def _even(x: float) -> int:
    return int(round(x / 2)) * 2


# --------------------------------------------------------------------------
# Asset choice
# --------------------------------------------------------------------------
def _audio_files(folder: Path) -> list[Path]:
    from src.sample_assets import OBSOLETE_NAMES   # old beep/whistle test audio: disabled, never used

    files = [p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in config.AUDIO_EXTENSIONS
             and not (config.SAMPLE_SUBDIR in p.parts and p.name in OBSOLETE_NAMES)]
    real = [p for p in files if config.SAMPLE_SUBDIR not in p.parts]
    return sorted(real or files)


def choose_music(mood: str, rng: random.Random, production: bool = False):
    """Background music via the configured provider (default: none = clean master)."""
    from src.music_provider import get_provider

    return get_provider().choose(mood, 0.0, rng, production)


def choose_sfx(rng: random.Random, production: bool = False) -> dict[str, list[Path]]:
    """SFX by filename keyword. Production: only files the rights registry approves."""
    if production:
        from src.asset_registry import get_registry

        files = [Path(r.path) for r in get_registry().scan("sfx") if r.production_ok]
    else:
        files = _audio_files(config.SFX_DIR)
    out: dict[str, list[Path]] = {k: [] for k in SFX_KINDS}
    for f in files:
        name = f.name.lower()
        for kind, words in SFX_KINDS.items():
            if any(w in name for w in words):
                out[kind].append(f)
                break
    return out


def plan_audio(*, duration: float, mood: str, cut_times: list[float], outro_start: float | None,
               rng: random.Random, production: bool) -> dict:
    """Decide music + SFX cues before rendering, so every asset can be rights-checked
    and credited. Returns {"music": MusicTrack-dict|None, "cues": [{path, time, gain, kind}]}."""
    music = choose_music(mood, rng, production)
    sfx = choose_sfx(rng, production)
    cues: list[dict] = []

    def pick(kind: str, last: list) -> Path:
        # vary the file: avoid repeating the previous one when alternatives exist
        options = [f for f in sfx[kind] if f not in last[-1:]] or sfx[kind]
        f = rng.choice(options)
        last.append(f)
        return f

    def cue(kind: str, f: Path, t: float, gain: float) -> None:
        jitter = rng.uniform(-1.5, 1.5)          # small level variation sounds less mechanical
        cues.append({"kind": kind, "path": str(f), "time": round(max(0.0, t), 3),
                     "gain": round(gain + jitter, 2)})

    used: list = []
    if sfx["impact"]:
        cue("impact", pick("impact", used), 0.0, config.SFX_VOLUME_DB + 2)
    if sfx["whoosh"]:
        n = 0
        for i, t in enumerate(cut_times[1:], 1):
            if n >= config.MAX_WHOOSHES:
                break
            if i % 2 == 1 or i <= 2:
                cue("whoosh", pick("whoosh", used), t - 0.12, config.SFX_VOLUME_DB - 3)
                n += 1
    if sfx["riser"] and outro_start and outro_start > 4:
        riser = pick("riser", used)
        rdur = min(media_duration(riser), 3.0)
        cue("riser", riser, outro_start - rdur, config.SFX_VOLUME_DB - 2)
    if sfx["glitch"] and outro_start:
        cue("glitch", pick("glitch", used), outro_start - 0.05, config.SFX_VOLUME_DB - 4)
    return {"music": music.to_dict() if music else None, "cues": cues}


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------
def _shot_filter(shot: dict, mood: str) -> str:
    ss = config.ZOOM_SUPERSAMPLE
    w2, h2 = _even(config.WIDTH * ss), _even(config.HEIGHT * ss)
    n = max(2, round(shot["duration"] * config.FPS))
    z = config.ZOOM_AMOUNT
    ease = f"(0.5-0.5*cos(PI*on/{n}))"
    cx, cy = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    if shot["zoom"] == "in":
        zexpr, x, y = f"1+{z}*{ease}", cx, cy
    elif shot["zoom"] == "out":
        zexpr, x, y = f"1+{z}*(1-{ease})", cx, cy
    elif shot["zoom"] == "pan_l":
        zexpr, x, y = f"{1 + z * 0.7}", f"(iw-iw/zoom)*(1-{ease})", cy
    else:  # pan_r
        zexpr, x, y = f"{1 + z * 0.7}", f"(iw-iw/zoom)*{ease}", cy
    parts = [
        f"scale={w2}:{h2}:force_original_aspect_ratio=increase:flags=lanczos",
        f"crop={w2}:{h2}",
        "setsar=1",
        f"fps={config.FPS}",
        f"zoompan=z='{zexpr}':x='{x}':y='{y}':d=1:s={config.WIDTH}x{config.HEIGHT}:fps={config.FPS}",
        GRADES.get(mood, GRADES["dark"]),
    ]
    if shot.get("flash"):
        parts.append("fade=t=in:st=0:d=0.12:color=white")
    parts.append("format=yuv420p")
    return ",".join(parts)


def render_shots(shots: list[dict], mood: str, work_dir: Path, label: str) -> Path:
    seg_dir = work_dir / "shots"
    seg_dir.mkdir(parents=True, exist_ok=True)
    from tqdm import tqdm

    files = []
    for i, shot in enumerate(tqdm(shots, desc=f"{label} shots", unit="shot", leave=False)):
        out = seg_dir / f"shot_{i:03d}.mp4"
        files.append(out)
        if out.exists() and out.stat().st_size > 0:
            continue  # resume: shot already rendered
        n = max(2, round(shot["duration"] * config.FPS))
        tmp = out.with_suffix(".tmp.mp4")
        run_ffmpeg(["-y", "-ss", f"{shot['start']:.3f}", "-t", f"{shot['duration'] + 0.5:.3f}",
                    "-i", shot["path"], "-vf", _shot_filter(shot, mood), "-frames:v", str(n),
                    "-an", "-c:v", "libx264", "-preset", config.SEGMENT_PRESET, "-crf", "16",
                    "-r", str(config.FPS), str(tmp)], desc=f"shot {i}")
        tmp.replace(out)

    concat_list = work_dir / "shots.txt"
    _write_concat_list(files, concat_list)
    body = work_dir / "body.mp4"
    run_ffmpeg(["-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(body)],
               desc="concat")
    return body


def _write_concat_list(files: list[Path], path: Path) -> None:
    def q(p: Path) -> str:
        return str(p.resolve()).replace("'", "'\\''")
    path.write_text("".join(f"file '{q(f)}'\n" for f in files), encoding="utf-8")   # FFmpeg reads UTF-8


def _stage_fonts(dest: Path) -> None:
    """Copy the bundled fonts into the render folder (tiny files; the work dir is temporary)."""
    dest.mkdir(parents=True, exist_ok=True)
    for f in config.FONTS_DIR.iterdir():
        if f.suffix.lower() in (".otf", ".ttf", ".ttc") and not (dest / f.name).exists():
            shutil.copyfile(f, dest / f.name)


def compose_final(*, body: Path, voice: Path, subtitles: Path, duration: float, audio: dict,
                  out_path: Path, label: str, overlay_ass: Path | None = None,
                  graphic: Path | None = None) -> dict:
    """Burn subtitles (+ credits/test overlay, + optional licensed graphic) and mix
    voice + planned music/SFX into the final 1080x1920 / 30 fps MP4."""
    D = round(duration, 3)
    inputs: list[str] = ["-i", str(body), "-i", str(voice)]
    fc: list[str] = []
    idx = 2
    # FFmpeg runs with cwd = the subtitles folder, and the fonts are copied next to
    # subtitles.ass, so the filter only sees relative names. An absolute Windows path
    # (C:\\Users\\...) in fontsdir= is split at the drive-letter colon by the filtergraph
    # parser: libass then opens the fonts folder as the subtitle file and FFmpeg stops
    # with "Error initializing filters ... Invalid argument".
    _stage_fonts(subtitles.parent / "fonts")
    vin = "[0:v]"
    if graphic:
        loop = ["-loop", "1"] if graphic.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else ["-stream_loop", "-1"]
        inputs += loop + ["-i", str(graphic)]
        fc.append(f"[{idx}:v]scale={config.WIDTH}:{config.HEIGHT},format=rgba[gfx]")
        fc.append(f"[0:v][gfx]overlay=0:0:shortest=1[base]")
        vin = "[base]"
        idx += 1
    subs = "ass=subtitles.ass:fontsdir=fonts"
    if overlay_ass:
        subs += f",ass={overlay_ass.name}:fontsdir=fonts"   # same folder (cwd), relative name
    fc.append(f"{vin}{subs},format=yuv420p[v]")

    stereo = "aformat=sample_rates=48000:channel_layouts=stereo"
    # Voice: remove rumble, a little presence for phone speakers, gentle compression.
    fc.append(f"[1:a]{stereo},highpass=f=80,equalizer=f=3200:t=q:w=1.2:g=2,"
              f"acompressor=threshold=-20dB:ratio=3:attack=5:release=120:makeup=2,"
              f"apad,atrim=0:{D},asplit=2[vo][vsc]")
    mix = ["[vo]"]

    music = audio.get("music")
    if music:
        inputs += ["-stream_loop", "-1", "-ss", f"{music.get('start', 0.0):.3f}", "-i", music["path"]]
        fc.append(f"[{idx}:a]{stereo},atrim=0:{D},volume={music.get('gain_db', config.MUSIC_VOLUME_DB)}dB,"
                  f"afade=t=in:d=0.6,afade=t=out:st={max(0.0, D - 1.8):.2f}:d=1.8[mu]")
        fc.append("[mu][vsc]sidechaincompress=threshold=0.04:ratio=6:attack=15:release=350[mud]")
        mix.append("[mud]")
        idx += 1
    else:
        fc.append("[vsc]anullsink")

    for c in audio.get("cues", []):
        inputs += ["-i", c["path"]]
        ms = int(c["time"] * 1000)
        fc.append(f"[{idx}:a]{stereo},volume={c['gain']}dB,adelay={ms}:all=1[s{idx}]")
        mix.append(f"[s{idx}]")
        idx += 1

    if len(mix) > 1:
        fc.append(f"{''.join(mix)}amix=inputs={len(mix)}:normalize=0:duration=first,atrim=0:{D},"
                  f"loudnorm=I={config.TARGET_LUFS}:TP=-1.5:LRA=11,aresample=48000,{stereo}[a]")
    else:
        fc.append(f"[vo]atrim=0:{D},loudnorm=I={config.TARGET_LUFS}:TP=-1.5:LRA=11,"
                  f"aresample=48000,{stereo}[a]")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    args = inputs + [
        "-filter_complex", ";".join(fc),
        "-map", "[v]", "-map", "[a]", "-t", f"{D}",
        "-r", str(config.FPS), "-c:v", "libx264", "-preset", config.VIDEO_PRESET,
        "-crf", str(config.VIDEO_CRF), "-maxrate", config.VIDEO_MAXRATE, "-bufsize", config.VIDEO_BUFSIZE, "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", config.AUDIO_BITRATE, "-ar", "48000",
        "-movflags", "+faststart", "-n", str(out_path),
    ]
    run_ffmpeg(args, duration=D, desc=f"{label} final", show_progress=True, cwd=subtitles.parent)
    return {"music": Path(music["path"]).name if music else None, "sfx_cues": len(audio.get("cues", [])),
            "graphic": graphic.name if graphic else None}


def verify_output(path: Path) -> dict:
    info = ffprobe_json(path)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    num, den = (int(x) for x in v["r_frame_rate"].split("/"))
    meta = {"width": int(v["width"]), "height": int(v["height"]), "fps": round(num / den, 2),
            "duration": round(float(info["format"]["duration"]), 2), "has_audio": a is not None,
            "size_mb": round(int(info["format"]["size"]) / 1e6, 2), "codec": v["codec_name"]}
    problems = []
    if (meta["width"], meta["height"]) != (config.WIDTH, config.HEIGHT):
        problems.append(f"resolution {meta['width']}x{meta['height']}")
    if abs(meta["fps"] - config.FPS) > 0.1:
        problems.append(f"fps {meta['fps']}")
    if not (config.MIN_DURATION - 0.5 <= meta["duration"] <= config.MAX_DURATION + 0.5):
        problems.append(f"duration {meta['duration']}s")
    if not meta["has_audio"]:
        problems.append("no audio")
    if problems:
        raise FactoryError("Rendered video failed spec check: " + ", ".join(problems))
    return meta


def extract_cover(video: Path, out: Path, at: float = 0.7) -> None:
    run_ffmpeg(["-n", "-ss", f"{at}", "-i", str(video), "-frames:v", "1", "-q:v", "3", str(out)],
               desc="cover")
