"""Step 6: AI voiceover.

Voice direction: a young (20-25) American male gamer talking to his friends -
friendly, relaxed, confident, slightly energetic, expressive on the shocking
bits. Not a deep documentary narrator, not a trailer voice, not a shouty
YouTube voice.

Engine order:
  1. ElevenLabs (voice chosen with FACTORY_VOICE_ID in .env)  - needs ELEVENLABS_API_KEY
  2. Piper (local neural TTS, FACTORY_PIPER_MODEL)            - offline, no API
  3. espeak-ng (robotic, offline)                              - test fallback
  4. silent timing track                                       - last-resort test fallback,
                                                                 always flagged as NO VOICEOVER
FACTORY_OFFLINE_VOICE=auto|piper|espeak|silent controls 2-4. Production batches still accept
only ElevenLabs (enforced in batch_generator); other engines make isolated TEST renders.

The output is always a 48 kHz mono WAV with leading silence trimmed so the
hook starts immediately. If the narration would exceed 45 s, ElevenLabs is
first asked to speak slightly faster (sounds natural); FFmpeg time-stretch
(max +8 %) is only the last resort.

Helpers:
  list_voices()     - find young American male voices (your account or the library)
  generate_sample() - render a short sample to evaluate a voice before a batch
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import re
import os
import shutil
import subprocess
import sys
from pathlib import Path

import config
from src.utils import FactoryError, FatalError, log, media_duration, retry, run_ffmpeg, unique_path


class _Transient(Exception):
    pass


# --------------------------------------------------------------------------
# Text preparation
# --------------------------------------------------------------------------
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")


def prepare_tts_text(text: str) -> str:
    """Light clean-up so the voice paces itself naturally.

    Subtitles keep the original script text; this only affects what is spoken.
    - paragraph breaks (blank lines) are kept: ElevenLabs pauses a beat on them
    - spaced dashes become commas (a short breath instead of an odd stop)
    - "…" becomes "..." (a natural trailing pause)
    - emoji and stray brackets are removed (they get read aloud or cause glitches)
    """
    text = text.replace("…", "...").replace("’", "'").replace("“", '"').replace("”", '"')
    text = _EMOJI.sub("", text)
    text = re.sub(r"[\[\]{}<>]", "", text)
    text = re.sub(r"\s+[—–-]\s+", ", ", text)
    paragraphs = [re.sub(r"[ \t]+", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    return "\n\n".join(p for p in paragraphs if p)


def script_tts_text(script: dict) -> str:
    """Hook / body / outro as paragraphs: a natural beat after the hook and before the outro."""
    s = script["script"]
    return prepare_tts_text(f"{s['hook']}\n\n{' '.join(s['body'])}\n\n{s['outro']}")


# --------------------------------------------------------------------------
# ElevenLabs
# --------------------------------------------------------------------------
def _client():
    from elevenlabs.client import ElevenLabs

    kwargs = {"api_key": config._env("ELEVENLABS_API_KEY"), "timeout": 120}
    if config._env("ELEVENLABS_BASE_URL"):
        kwargs["base_url"] = config._env("ELEVENLABS_BASE_URL")
    return ElevenLabs(**kwargs)


def require_voice_id() -> str:
    if not config.VOICE_ID:
        raise FatalError("No ElevenLabs voice selected. Set FACTORY_VOICE_ID in .env "
                         "(run `python main.py --list-voices` to find a young American male voice).")
    return config.VOICE_ID


def voice_settings_summary(speed: float | None = None) -> dict:
    return {"voice_id": config.VOICE_ID or None, "model_id": config.ELEVENLABS_MODEL_ID,
            "stability": config.ELEVENLABS_STABILITY, "similarity_boost": config.ELEVENLABS_SIMILARITY,
            "style": config.ELEVENLABS_STYLE, "speed": speed or config.ELEVENLABS_SPEED,
            "speaker_boost": config.ELEVENLABS_SPEAKER_BOOST}


def _elevenlabs_tts(text: str, raw_path: Path, speed: float | None = None) -> None:
    from elevenlabs import VoiceSettings
    from elevenlabs.core import ApiError

    voice_id = require_voice_id()
    client = _client()
    settings = VoiceSettings(
        stability=config.ELEVENLABS_STABILITY,
        similarity_boost=config.ELEVENLABS_SIMILARITY,
        style=config.ELEVENLABS_STYLE,
        use_speaker_boost=config.ELEVENLABS_SPEAKER_BOOST,
        speed=speed or config.ELEVENLABS_SPEED,
    )
    extra = {"seed": config.ELEVENLABS_SEED} if config.ELEVENLABS_SEED is not None else {}

    def call():
        try:
            audio = client.text_to_speech.convert(
                voice_id=voice_id,
                text=text,
                model_id=config.ELEVENLABS_MODEL_ID,
                output_format="mp3_44100_192",
                voice_settings=settings,
                apply_text_normalization="auto",
                **extra,
            )
            with open(raw_path, "wb") as f:
                for chunk in audio:
                    if chunk:
                        f.write(chunk)
        except ApiError as exc:
            status = exc.status_code or 0
            if status in (429,) or status >= 500:
                raise _Transient(f"ElevenLabs {status}: {exc.body}") from exc
            if status == 401:
                raise FatalError("ElevenLabs rejected ELEVENLABS_API_KEY (401).") from exc
            if status == 402 or "quota" in str(exc.body).lower():
                raise FatalError("ElevenLabs quota exhausted / payment required.") from exc
            if status in (400, 404) and "voice" in str(exc.body).lower():
                raise FatalError(f"ElevenLabs can't use voice '{voice_id}' ({status}). Check FACTORY_VOICE_ID "
                                 "- library voices must be added to My Voices first.") from exc
            raise FactoryError(f"ElevenLabs error {status}: {exc.body}") from exc
        except (ConnectionError, TimeoutError, OSError) as exc:
            raise _Transient(str(exc)) from exc

    retry(call, attempts=config.API_RETRIES, retry_on=(_Transient,), what="ElevenLabs TTS", base_delay=3)
    if not raw_path.exists() or raw_path.stat().st_size < 1000:
        raise FactoryError("ElevenLabs returned empty audio.")


# --------------------------------------------------------------------------
# Offline fallbacks (testing only)
# --------------------------------------------------------------------------
ESPEAK_HELP = ("Install espeak-ng for an offline test voice: Linux `apt install espeak-ng`, "
               "macOS `brew install espeak-ng`, Windows: the .msi from "
               "https://github.com/espeak-ng/espeak-ng/releases (or set ESPEAK_NG_PATH to espeak-ng.exe).")
_SILENT_WARNED = False


def find_espeak() -> str | None:
    """espeak-ng binary: ESPEAK_NG_PATH, then PATH, then the default Windows install folder
    (the Windows installer does not add itself to PATH)."""
    env = os.environ.get("ESPEAK_NG_PATH", "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    found = shutil.which("espeak-ng") or shutil.which("espeak")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            exe = Path(base) / "eSpeak NG" / "espeak-ng.exe"
            if exe.is_file():
                return str(exe)
    return None


def _espeak_tts(text: str, raw_path: Path, speed: float | None = None) -> None:
    binary = find_espeak()
    if not binary:
        raise FactoryError("espeak-ng not installed")
    # en-us male variant, slightly higher pitch than before for a younger sound
    res = subprocess.run([binary, "-v", "en-us+m3", "-s", "165", "-p", "50", "-g", "2",
                          "-w", str(raw_path), text], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise FactoryError(f"espeak-ng failed: {res.stderr[:200]}")


PIPER_HELP = ("Piper setup: `pip install piper-tts` in this project's .venv, then put the voice model "
              "(<name>.onnx) AND its config (<name>.onnx.json) in assets/voices/piper/, or point "
              "FACTORY_PIPER_MODEL at the .onnx file. See README > Piper.")
_PIPER_SKIP_LOGGED = False


def piper_speaker() -> int:
    raw = str(config.PIPER_SPEAKER).strip()
    if not raw.isdigit():
        raise FactoryError(f"FACTORY_PIPER_SPEAKER must be a whole number >= 0 (got {raw!r}).")
    return int(raw)


def piper_files() -> tuple[Path, Path]:
    """(model .onnx, config .onnx.json) - absolute, relative paths resolved from the project folder."""
    model = config.piper_model_path()
    return model, model.with_name(model.name + ".json")


def _piper_module_available() -> bool:
    return importlib.util.find_spec("piper") is not None


def piper_problem() -> str | None:
    """Why Piper can't be used right now (None = ready). Checks the package, the model, its
    .onnx.json config and the speaker ID - nothing is downloaded."""
    model, cfg = piper_files()
    if not _piper_module_available():
        return f"the Piper package is not installed for {sys.executable}. {PIPER_HELP}"
    if not model.is_file():
        return f"Piper model not found: {model}. {PIPER_HELP}"
    if not cfg.is_file():
        return f"Piper model config not found: {cfg} (it must sit next to the model). {PIPER_HELP}"
    try:
        speaker = piper_speaker()
        meta = json.loads(cfg.read_text(encoding="utf-8"))
    except FactoryError as exc:
        return str(exc)
    except (OSError, ValueError) as exc:
        return f"Piper model config {cfg} is not valid JSON ({exc})."
    speakers = int(meta.get("num_speakers") or 1) if isinstance(meta, dict) else 1
    if speaker >= speakers:
        return (f"FACTORY_PIPER_SPEAKER={speaker} but {model.name} has {speakers} speaker(s) "
                f"(valid IDs 0-{speakers - 1}).")
    return None


def piper_command(model: Path, speaker: int, out: Path) -> list[str]:
    """`python -m piper` with THIS interpreter (the project's .venv); text is sent on stdin."""
    return [sys.executable, "-m", "piper", "-m", str(model), "-s", str(speaker), "-f", str(out)]


def _piper_tts(text: str, raw_path: Path, speed: float | None = None) -> None:
    problem = piper_problem()
    if problem:
        raise FactoryError(problem)
    model, _ = piper_files()
    cmd = piper_command(model, piper_speaker(), raw_path)
    line = " ".join(text.split())          # one input line -> one WAV file
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    raw_path.unlink(missing_ok=True)
    try:
        res = subprocess.run(cmd, input=line.encode("utf-8"), capture_output=True, env=env,
                             cwd=str(config.ROOT), timeout=config.PIPER_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise FactoryError(f"Piper took longer than {config.PIPER_TIMEOUT}s and was stopped.") from exc
    except OSError as exc:
        raise FactoryError(f"Piper could not be started ({exc}).") from exc
    if res.returncode != 0:
        tail = res.stderr.decode("utf-8", "replace").strip()[-800:]
        raise FactoryError(f"Piper failed (exit {res.returncode}): {tail or 'no error output'}\n"
                           f"Command: {subprocess.list2cmdline(cmd)}")
    if not raw_path.is_file() or raw_path.stat().st_size < 1000:
        raise FactoryError(f"Piper finished but wrote no audio to {raw_path}.")


def _silent_track(text: str, raw_path: Path, speed: float | None = None) -> None:
    """NOT a voice: a silent track of the estimated narration length, so timing,
    subtitles and the render can still be tested. Always announced with a warning."""
    global _SILENT_WARNED
    if not config.ALLOW_SILENT_VOICE:
        raise FactoryError("No speech engine available (no ElevenLabs key in use, Piper not set up, espeak-ng "
                           "not found) and FACTORY_ALLOW_SILENT_VOICE=false. " + PIPER_HELP + " " + ESPEAK_HELP)
    if not _SILENT_WARNED:
        _SILENT_WARNED = True
        why = ("FACTORY_OFFLINE_VOICE=silent" if config.OFFLINE_VOICE == "silent"
               else "neither Piper nor espeak-ng is available")
        log.warning("⚠  NO SPEECH ENGINE: %s, so these test videos get a SILENT placeholder track instead "
                    "of a voiceover (subtitles + timing only). %s", why, PIPER_HELP)
    seconds = max(config.MIN_DURATION - 2, len(text.split()) / 2.6)
    run_ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", f"{seconds:.2f}", str(raw_path)],
               desc="silent voice")


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------
def audio_levels(path: Path) -> tuple[float, float]:
    """(mean dBFS, peak dBFS) via FFmpeg volumedetect."""
    import subprocess

    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect",
                          "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8",
                         errors="replace").stderr
    def grab(key: str) -> float:
        m = re.search(rf"{key}:\s*(-?[\d.]+|-inf) dB", err)
        return float(m.group(1)) if m and m.group(1) != "-inf" else float("-inf")
    return grab("mean_volume"), grab("max_volume")


def _trim(raw: Path, out: Path, engine: str) -> float:
    af = (f"silenceremove=start_periods=1:start_threshold={config.MIN_SPEECH_DBFS:g}dB:start_silence=0.05"
          if engine != "silent" else "anull")
    run_ffmpeg(["-y", "-i", str(raw), "-af", f"{af},aresample=48000", "-ac", "1", str(out)], desc="voice trim")
    try:
        dur = media_duration(out)
    except FactoryError:
        dur = 0.0          # e.g. header-only WAV: the trim removed everything
    if engine != "silent":
        raw_dur = media_duration(raw)
        if dur < max(0.5, 0.25 * raw_dur):
            mean, peak = audio_levels(raw)
            raise FactoryError(
                f"{engine} voice audio contains no audible speech: peak {peak:.1f} dBFS, mean {mean:.1f} dBFS "
                f"(speech must exceed {config.MIN_SPEECH_DBFS:g} dBFS; {raw_dur:.1f}s received, {dur:.1f}s left "
                f"after trimming leading silence). The audio is silent or far too quiet - check the voice/"
                f"model output; nothing was rendered with it.")
    return dur


def voice_engines(mock: bool, quiet: bool = False) -> list[tuple[str, callable, str]]:
    """Engines to try, in order: ElevenLabs (real runs with a key), then the offline chain
    chosen by FACTORY_OFFLINE_VOICE. An explicitly selected offline engine that is not
    available is an error - it never quietly turns into a silent track."""
    global _PIPER_SKIP_LOGGED
    # Real production runs use the explicitly configured production engine.
    # Mock/test runs are deliberately isolated and obey OFFLINE_VOICE instead,
    # so auto/espeak/silent tests never get overridden by the production default.
    if not mock and config.VOICE_ENGINE == "elevenlabs" and config.has_elevenlabs_key():
        return [("elevenlabs", _elevenlabs_tts, "voice_raw.mp3")]
    if not mock and config.VOICE_ENGINE == "piper":
        problem = piper_problem()
        if problem:
            raise FactoryError(f"FACTORY_VOICE_ENGINE=piper but Piper is not available: {problem}")
        return [("piper", _piper_tts, "voice_raw.wav")]
    engines: list[tuple[str, callable, str]] = []
    mode = config.OFFLINE_VOICE
    if mode not in config.OFFLINE_VOICE_MODES:
        raise FactoryError(f"FACTORY_OFFLINE_VOICE must be one of {', '.join(config.OFFLINE_VOICE_MODES)} "
                           f"(got {mode!r})")
    if mode == "piper":
        problem = piper_problem()
        if problem:
            raise FactoryError(f"FACTORY_OFFLINE_VOICE=piper but Piper is not available: {problem}")
        return engines + [("piper", _piper_tts, "voice_raw.wav")]
    if mode == "espeak":
        if not find_espeak():
            raise FactoryError("FACTORY_OFFLINE_VOICE=espeak but espeak-ng was not found. " + ESPEAK_HELP)
        return engines + [("espeak-ng", _espeak_tts, "voice_raw.wav")]
    if mode == "auto":
        problem = piper_problem()
        if problem is None:
            engines.append(("piper", _piper_tts, "voice_raw.wav"))
        elif not _PIPER_SKIP_LOGGED and not quiet:
            _PIPER_SKIP_LOGGED = True
            log.info("  Piper offline voice not used: %s", problem)
        if find_espeak():
            engines.append(("espeak-ng", _espeak_tts, "voice_raw.wav"))
    engines.append(("silent", _silent_track, "voice_raw.wav"))
    return engines


def offline_voice_name() -> str:
    """The offline voice a test run will use (for status messages)."""
    try:
        names = [n for n, _, _ in voice_engines(mock=True, quiet=True)]
    except FactoryError as exc:
        return f"ERROR - {exc}"
    return {"piper": "Piper", "espeak-ng": "espeak-ng (robotic)",
            "silent": "NONE - SILENT test track (flagged as NO VOICEOVER)"}[names[0]]


def generate_voice(text: str, work_dir: Path, mock: bool, tts_text: str | None = None,
                   max_seconds: float | None = None) -> dict:
    """Create voice.wav in work_dir. Returns {path, duration, engine, tempo, speed}.

    `text` is the narration; `tts_text` (optional) is the same narration with
    paragraph breaks for pacing. `max_seconds` defaults to the 45 s video limit.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    out = work_dir / "voice.wav"
    spoken = tts_text or prepare_tts_text(text)

    if not mock and not config.has_elevenlabs_key():
        log.warning("  ELEVENLABS_API_KEY not set - using offline test voice")
    engines = voice_engines(mock)

    engine_used = None
    raw = None
    fn = None
    for name, fn_, fname in engines:
        raw = work_dir / fname
        try:
            fn_(spoken, raw)
            engine_used, fn = name, fn_
            break
        except FactoryError as exc:
            # a real API failure, or an engine the user explicitly selected, stops this video
            # instead of silently degrading
            if name == "elevenlabs" or len(engines) == 1:
                raise
            if name == "piper":
                log.warning("  Piper failed, falling back to the next offline voice: %s", exc)
            else:
                log.debug("voice engine %s unavailable: %s", name, exc)
    if engine_used is None or raw is None:
        raise FactoryError("No voice engine available")

    # Trim leading silence (hook must start immediately), normalise format.
    trimmed = work_dir / "voice_trim.wav"
    dur = _trim(raw, trimmed, engine_used)

    max_voice = max_seconds or (config.MAX_DURATION - config.TAIL_SECONDS)
    speed = config.ELEVENLABS_SPEED

    # Too long? Ask ElevenLabs to talk a little faster first - far more natural than time-stretching.
    if engine_used == "elevenlabs" and dur > max_voice and speed < config.ELEVENLABS_MAX_SPEED:
        new_speed = round(min(config.ELEVENLABS_MAX_SPEED, speed * dur / max_voice * 1.02), 3)
        log.info("  narration %.1fs > %.1fs: re-voicing at speed %.2f", dur, max_voice, new_speed)
        fn(spoken, raw, speed=new_speed)
        speed = new_speed
        dur = _trim(raw, trimmed, engine_used)

    tempo = 1.0
    if dur > max_voice:
        tempo = min(dur / max_voice, config.MAX_ATEMPO)
        log.info("  narration %.1fs > %.1fs: time-stretching x%.3f", dur, max_voice, tempo)
        if dur / tempo > max_voice + 0.01:
            raise FactoryError(f"Narration is {dur:.1f}s - too long for a 45s video even at "
                               f"x{config.MAX_ATEMPO}. Shorten the script.")
    run_ffmpeg(["-y", "-i", str(trimmed), "-af", f"atempo={tempo:.4f}" if tempo != 1.0 else "anull",
                "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(out)], desc="voice finalize")
    dur = media_duration(out)
    for p in (raw, trimmed):
        p.unlink(missing_ok=True)
    return {"path": str(out), "duration": round(dur, 3), "engine": engine_used, "tempo": round(tempo, 4),
            "speed": speed if engine_used == "elevenlabs" else None,
            "voice_id": config.VOICE_ID if engine_used == "elevenlabs" else None}


# --------------------------------------------------------------------------
# Voice sample (evaluate before a batch)
# --------------------------------------------------------------------------
SAMPLE_TEXT = """Okay, but hear me out... what if Jason is actually hiding something from Lucia?

I mean, think about it. There are a few details that make this theory way more interesting than it sounds. Jason always seems a little too calm... like he already knows how this ends.

Nothing's confirmed, it's just a theory. But if I'm right? That twist is gonna hit hard.

So what do you think? Is Jason hiding something?"""


def generate_sample(text: str | None = None, mock: bool = False) -> dict:
    """Render a ~20-25 s sample to output/voice_samples/ (never overwrites)."""
    text = (text or SAMPLE_TEXT).strip()
    out_dir = config.OUTPUT_DIR / "voice_samples"
    work = config.WORK_DIR / "voice_sample"
    res = generate_voice(re.sub(r"\s+", " ", text), work, mock=mock, tts_text=prepare_tts_text(text),
                         max_seconds=120)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = (res.get("voice_id") or res["engine"])[:12]
    dest = unique_path(out_dir / f"voice_sample_{stamp}_{tag}.mp3")
    dest.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(["-n", "-i", res["path"], "-af", "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000",
                "-c:a", "libmp3lame", "-b:a", "192k", str(dest)], desc="sample mp3")
    shutil.rmtree(work, ignore_errors=True)
    words = len(re.findall(r"[A-Za-z0-9']+", text))
    return {"path": str(dest), "duration": res["duration"], "engine": res["engine"],
            "words": words, "words_per_minute": round(words / res["duration"] * 60) if res["duration"] else None,
            "settings": voice_settings_summary(res.get("speed")) if res["engine"] == "elevenlabs" else None}


# --------------------------------------------------------------------------
# Voice discovery
# --------------------------------------------------------------------------
_TARGET = {"gender": "male", "age": ("young",), "accent": ("american",),
           "style": ("conversational", "casual", "friendly", "social", "chill", "relaxed", "energetic", "upbeat")}
_AVOID = ("deep", "documentary", "trailer", "narrat", "old", "middle", "british", "australian", "gravelly")


def _match_score(meta: str, gender: str, age: str, accent: str) -> int:
    meta = meta.lower()
    score = 0
    score += 3 if gender.lower() == "male" else -5 if gender else 0
    score += 3 if any(a in age.lower() for a in _TARGET["age"]) else -2 if age else 0
    score += 2 if any(a in accent.lower() for a in _TARGET["accent"]) else -2 if accent else 0
    score += sum(1 for w in _TARGET["style"] if w in meta)
    score -= sum(1 for w in _AVOID if w in meta)
    return score


def list_voices(source: str = "account", limit: int = 15) -> list[dict]:
    """Rank voices by fit for 'young American male, conversational'.

    source="account": voices in your ElevenLabs account (usable right away).
    source="library": the public Voice Library, pre-filtered (add one to My Voices to use it).
    """
    if not config.has_elevenlabs_key():
        raise FactoryError("ELEVENLABS_API_KEY is not set - add it to .env first.")
    from elevenlabs.core import ApiError

    client = _client()
    rows: list[dict] = []
    try:
        if source == "library":
            resp = client.voices.get_shared(page_size=60, gender="male", age="young", accent="american",
                                            language="en", sort="usage_character_count_1y")
            for v in resp.voices:
                meta = " ".join(filter(None, [v.descriptive, v.use_case, v.description or ""]))
                rows.append({"voice_id": v.voice_id, "name": v.name, "gender": v.gender or "",
                             "age": v.age or "", "accent": v.accent or "", "style": v.descriptive or "",
                             "use_case": v.use_case or "", "preview_url": v.preview_url,
                             "score": _match_score(meta, v.gender or "", v.age or "", v.accent or "")})
        else:
            token = None
            while True:
                resp = client.voices.search(page_size=100, next_page_token=token)
                for v in resp.voices:
                    lb = {k.lower(): str(val) for k, val in (v.labels or {}).items()}
                    meta = " ".join([*lb.values(), v.description or "", v.name or ""])
                    rows.append({"voice_id": v.voice_id, "name": v.name, "gender": lb.get("gender", ""),
                                 "age": lb.get("age", ""), "accent": lb.get("accent", ""),
                                 "style": lb.get("descriptive", lb.get("description", "")),
                                 "use_case": lb.get("use_case", lb.get("use case", "")),
                                 "preview_url": v.preview_url,
                                 "score": _match_score(meta, lb.get("gender", ""), lb.get("age", ""),
                                                       lb.get("accent", ""))})
                token = getattr(resp, "next_page_token", None)
                if not getattr(resp, "has_more", False) or not token:
                    break
    except ApiError as exc:
        if exc.status_code == 401:
            raise FatalError("ElevenLabs rejected ELEVENLABS_API_KEY (401).") from exc
        raise FactoryError(f"ElevenLabs error {exc.status_code}: {exc.body}") from exc
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows[:limit]
