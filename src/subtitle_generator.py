"""Step 9: Whisper-synchronised, animated subtitles (ASS) + plain SRT.

1. Whisper (faster-whisper, or openai-whisper) transcribes the voiceover
   with word-level timestamps.
2. Those timings are aligned onto the *script* words (so subtitles always
   show the exact script text, never Whisper misspellings).
3. If Whisper is unavailable (no model / offline), timings are estimated
   from word length and punctuation pauses.
4. An ASS file is written with: 1-3 word chunks, pop-in animation, the
   currently spoken word in yellow, keywords in red, a hook title card and
   a persistent "fan theory" disclaimer.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path

import config
from src.utils import atomic_write_text, log, write_json

_WHISPER = None  # cached model


@dataclass
class Word:
    text: str          # display text (script spelling)
    start: float
    end: float
    key: str = ""      # normalised for matching
    sentence_end: bool = False
    clause_end: bool = False


def _norm(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", w.lower().replace("’", "'"))


def script_words(text: str) -> list[Word]:
    out: list[Word] = []
    for raw in text.split():
        key = _norm(raw)
        if not key:
            continue
        out.append(Word(text=raw, start=0.0, end=0.0, key=key,
                        sentence_end=bool(re.search(r"[.!?…]+[\"')]*$", raw)),
                        clause_end=bool(re.search(r"[,;:—–-]$", raw))))
    return out


# --------------------------------------------------------------------------
# Whisper
# --------------------------------------------------------------------------
_WHISPER_ERROR: str | None = None  # remember a failed load so we don't retry per video


def _load_whisper():
    global _WHISPER, _WHISPER_ERROR
    if _WHISPER is not None:
        return _WHISPER
    if _WHISPER_ERROR:
        raise RuntimeError(_WHISPER_ERROR)
    try:
        _WHISPER = _load_whisper_backend()
    except Exception as exc:
        _WHISPER_ERROR = str(exc).splitlines()[0][:400] if str(exc) else type(exc).__name__
        raise
    return _WHISPER


def _load_whisper_backend():
    # Keep the REAL import error. On Windows faster-whisper usually "fails to import"
    # because a native dependency (ctranslate2 / onnxruntime / av) cannot load its DLLs,
    # e.g. a missing Microsoft Visual C++ Redistributable. Falling back blindly to
    # openai-whisper used to replace that with a misleading "No module named 'whisper'".
    try:
        from faster_whisper import WhisperModel
    except Exception as fw_exc:  # ImportError, OSError (DLL load failed), ...
        try:
            import whisper  # optional openai-whisper fallback
        except ImportError:
            raise RuntimeError(f"faster-whisper could not be imported: {whisper_import_hint(fw_exc)}") from fw_exc
        log.warning("  faster-whisper unavailable (%s); using openai-whisper", fw_exc)
        return ("openai", whisper.load_model(config.WHISPER_MODEL))
    return ("faster", WhisperModel(config.WHISPER_MODEL, device=config.WHISPER_DEVICE,
                                   compute_type=config.WHISPER_COMPUTE_TYPE))


def whisper_import_hint(exc: BaseException) -> str:
    """One-line explanation + fix for a faster-whisper import failure."""
    msg = f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}".strip()
    low = msg.lower()
    if isinstance(exc, ModuleNotFoundError) and getattr(exc, "name", "") == "faster_whisper":
        return f"{msg} -> pip install -r requirements.txt"
    if "dll" in low or isinstance(exc, OSError):
        return (f"{msg} -> a native library failed to load. On Windows install the Microsoft Visual C++ "
                f"Redistributable (x64), then `pip install --force-reinstall faster-whisper ctranslate2 "
                f"onnxruntime av`")
    if "numpy" in low:
        return f"{msg} -> `pip install --upgrade --force-reinstall numpy ctranslate2 onnxruntime`"
    return f"{msg} -> `pip install --upgrade --force-reinstall faster-whisper`"


WHISPER_SAMPLE_RATE = 16000


def load_audio_16k(audio: Path):
    """Decode any audio file with FFmpeg to the 16 kHz mono float32 array Whisper expects.

    Whisper gets samples, not a file path, so its own decoders are never used: faster-whisper
    decodes paths with PyAV and passes `metadata_errors=`, which newer PyAV releases removed
    ("open() got an unexpected keyword argument 'metadata_errors'").
    """
    import numpy as np

    res = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(audio),
                          "-vn", "-ac", "1", "-ar", str(WHISPER_SAMPLE_RATE), "-f", "s16le", "-"],
                         capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg could not decode {audio} for Whisper: "
                           f"{res.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    samples = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        raise RuntimeError(f"{audio} contains no audio for Whisper")
    return samples


def whisper_words(audio: Path, prompt: str) -> list[tuple[str, float, float]]:
    kind, model = _load_whisper()
    samples = load_audio_16k(audio)
    words: list[tuple[str, float, float]] = []
    if kind == "faster":
        segments, _ = model.transcribe(samples, language="en", word_timestamps=True,
                                       initial_prompt=prompt[:800], beam_size=5, vad_filter=False)
        for seg in segments:
            for w in seg.words or []:
                words.append((w.word.strip(), float(w.start), float(w.end)))
    else:
        result = model.transcribe(samples, language="en", word_timestamps=True, initial_prompt=prompt[:800])
        for seg in result["segments"]:
            for w in seg.get("words", []):
                words.append((w["word"].strip(), float(w["start"]), float(w["end"])))
    return words


def align(script: list[Word], heard: list[tuple[str, float, float]], duration: float) -> list[Word]:
    """Copy Whisper timings onto script words; interpolate the gaps."""
    heard_keys = [_norm(w) for w, _, _ in heard]
    sm = SequenceMatcher(None, [w.key for w in script], heard_keys, autojunk=False)
    timed = [False] * len(script)
    for a, b, size in sm.get_matching_blocks():
        for k in range(size):
            _, s, e = heard[b + k]
            script[a + k].start, script[a + k].end = s, e
            timed[a + k] = True

    # Interpolate unmatched runs between known neighbours by character weight.
    i = 0
    n = len(script)
    while i < n:
        if timed[i]:
            i += 1
            continue
        j = i
        while j < n and not timed[j]:
            j += 1
        left = script[i - 1].end if i > 0 else 0.0
        right = script[j].start if j < n else max(duration - 0.1, left + 0.3 * (j - i))
        weights = [max(len(w.key), 2) for w in script[i:j]]
        total = sum(weights)
        t = left
        for k, wgt in enumerate(weights):
            span = (right - left) * wgt / total
            script[i + k].start, script[i + k].end = t, t + span
            t += span
        i = j
    return script


def estimate(script: list[Word], duration: float) -> list[Word]:
    """Fallback timing: proportional to syllable-ish weight plus punctuation pauses."""
    def weight(w: Word) -> float:
        syll = max(1, len(re.findall(r"[aeiouy]+", w.key)))
        return syll * 1.0 + len(w.key) * 0.08

    pauses = [0.42 if w.sentence_end else 0.18 if w.clause_end else 0.0 for w in script]
    speech = max(1.0, duration - 0.15 - sum(pauses))
    total = sum(weight(w) for w in script)
    t = 0.05
    for w, p in zip(script, pauses):
        span = speech * weight(w) / total
        w.start, w.end = t, t + span
        t += span + p
    return script


def time_words(text: str, audio: Path, duration: float, use_whisper: bool = True) -> tuple[list[Word], str]:
    words = script_words(text)
    if use_whisper:
        try:
            heard = whisper_words(audio, text)
            if len(heard) >= max(5, len(words) // 3):
                return align(words, heard, duration), "whisper"
            log.warning("  Whisper heard only %d words; falling back to estimated timing", len(heard))
        except Exception as exc:  # model download blocked, no backend, decode error...
            log.warning("  Whisper unavailable (%s); using estimated timing", str(exc).splitlines()[0][:400])
    return estimate(words, duration), "estimated"


# --------------------------------------------------------------------------
# ASS / SRT writers
# --------------------------------------------------------------------------
def _ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _bgr(hex_rgb: str, alpha: str = "00") -> str:
    r, g, b = hex_rgb[0:2], hex_rgb[2:4], hex_rgb[4:6]
    return f"&H{alpha}{b}{g}{r}".upper()


def _display(word: str) -> str:
    w = word.upper()
    w = re.sub(r"[,;:]+$", "", w)          # drop trailing commas etc.
    w = re.sub(r"(?<![.])\.$", "", w)       # drop single trailing period, keep "..."
    return w.replace("{", "(").replace("}", ")")


def _chunk(words: list[Word]) -> list[list[Word]]:
    chunks: list[list[Word]] = []
    cur: list[Word] = []
    for w in words:
        projected = len(" ".join(_display(x.text) for x in cur + [w]))
        if cur and (len(cur) >= config.SUB_MAX_WORDS or projected > config.SUB_MAX_CHARS):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if w.sentence_end or w.clause_end:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words: list[Word], *, title: str, hook_word_count: int, highlight: list[str],
              duration: float, out_path: Path) -> None:
    hl = {_norm(h) for h in highlight if _norm(h)}

    def is_key(w: Word) -> bool:
        return w.key in hl or any(len(h) >= 4 and w.key.startswith(h) for h in hl)

    white, active, red = _bgr(config.COLOR_TEXT), _bgr(config.COLOR_ACTIVE), _bgr(config.COLOR_HIGHLIGHT)
    fs = config.SUB_FONT_SIZE
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {config.WIDTH}
PlayResY: {config.HEIGHT}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{config.SUB_FONT},{fs},{white},{white},&H00000000,&H96000000,0,0,0,0,100,100,1,0,1,7,3,5,70,70,0,1
Style: Hook,{config.SUB_FONT},{int(fs * 1.12)},{white},{white},&H00000000,&H96000000,0,0,0,0,100,100,1,0,1,8,3,5,60,60,0,1
Style: Title,Bebas Neue,92,&H00000000,&H00000000,{_bgr("FFE14D")},&H00000000,-1,0,0,0,100,100,2,0,3,18,0,8,80,80,0,1
Style: Disclaimer,Montserrat ExtraBold,38,&H33FFFFFF,&H33FFFFFF,&H64000000,&H00000000,0,0,0,0,100,100,3,0,1,3,0,8,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: list[str] = []
    # Persistent disclaimer - theories are never presented as fact.
    lines.append(f"Dialogue: 3,{_ass_time(0)},{_ass_time(duration)},Disclaimer,,0,0,0,,"
                 f"{{\\pos(540,235)\\fad(300,0)}}{config.DISCLAIMER_TEXT}")
    # Hook title card for the first ~2.8 s.
    title_txt = re.sub(r"[{}]", "", title.upper())
    lines.append(f"Dialogue: 2,{_ass_time(0)},{_ass_time(2.8)},Title,,0,0,0,,"
                 f"{{\\pos(540,330)\\fad(120,250)\\fscx70\\fscy70\\t(0,140,\\fscx104\\fscy104)"
                 f"\\t(140,220,\\fscx100\\fscy100)}}{title_txt}")

    y = config.SUB_Y
    chunks = _chunk(words)
    flat_index = 0
    for ci, chunk in enumerate(chunks):
        style = "Hook" if flat_index < hook_word_count else "Sub"
        start = chunk[0].start
        nxt = chunks[ci + 1][0].start if ci + 1 < len(chunks) else None
        end = chunk[-1].end + 0.25
        if nxt is not None and nxt - chunk[-1].end < 0.6:
            end = nxt
        end = min(end, duration)
        for wi, w in enumerate(chunk):
            ev_start = start if wi == 0 else w.start
            ev_end = end if wi == len(chunk) - 1 else chunk[wi + 1].start
            if ev_end - ev_start < 0.02:
                continue
            parts = []
            for k, other in enumerate(chunk):
                txt = _display(other.text)
                if k == wi:
                    parts.append(f"{{\\c{active}\\fscx108\\fscy108}}{txt}{{\\c{white}\\fscx100\\fscy100}}")
                elif is_key(other):
                    parts.append(f"{{\\c{red}}}{txt}{{\\c{white}}}")
                else:
                    parts.append(txt)
            anim = (f"\\fscx72\\fscy72\\t(0,90,\\fscx106\\fscy106)\\t(90,160,\\fscx100\\fscy100)"
                    if wi == 0 else "")
            lines.append(f"Dialogue: 1,{_ass_time(ev_start)},{_ass_time(ev_end)},{style},,0,0,0,,"
                         f"{{\\an5\\pos(540,{y}){anim}}}" + " ".join(parts))
        flat_index += len(chunk)

    atomic_write_text(out_path, header + "\n".join(lines) + "\n")


def build_srt(words: list[Word], out_path: Path) -> None:
    blocks = []
    for i, chunk in enumerate(_chunk(words), 1):
        text = " ".join(w.text for w in chunk)
        blocks.append(f"{i}\n{_srt_time(chunk[0].start)} --> {_srt_time(chunk[-1].end)}\n{text}\n")
    atomic_write_text(out_path, "\n".join(blocks))


def generate_subtitles(*, narration: str, hook: str, title: str, highlight: list[str],
                       voice_path: Path, voice_duration: float, video_duration: float,
                       work_dir: Path, use_whisper: bool = True) -> dict:
    words, method = time_words(narration, voice_path, voice_duration, use_whisper)
    ass = work_dir / "subtitles.ass"
    srt = work_dir / "subtitles.srt"
    build_ass(words, title=title, hook_word_count=len(script_words(hook)), highlight=highlight,
              duration=video_duration, out_path=ass)
    build_srt(words, srt)
    write_json(work_dir / "word_timings.json", [asdict(w) for w in words])
    return {"ass": str(ass), "srt": str(srt), "method": method, "words": len(words),
            "first_word_at": round(words[0].start, 3) if words else None}


def build_overlay_ass(out_path: Path, *, duration: float, credits: list[str],
                      test_label: str | None = None) -> Path:
    """Second subtitle layer rendered at compose time (after footage/SFX are known):

    * on-screen credits (short form, e.g. "Credit: GTA Town, via gtatown.com") during the
      last few seconds - full credits with individual asset links go in the caption;
    * a "TEST RENDER" stamp for test/mock renders, which must never be published.
    """
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {config.WIDTH}
PlayResY: {config.HEIGHT}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Credit,Montserrat ExtraBold,30,&H1AFFFFFF,&H1AFFFFFF,&H64000000,&H00000000,0,0,0,0,100,100,1,0,1,3,0,8,60,60,0,1
Style: Test,Montserrat Black,44,{_bgr("FFFFFF")},{_bgr("FFFFFF")},{_bgr("C40000")},&H00000000,0,0,0,0,100,100,2,0,3,14,0,8,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: list[str] = []
    if test_label:
        lines.append(f"Dialogue: 5,{_ass_time(0)},{_ass_time(duration)},Test,,0,0,0,,"
                     f"{{\\pos(540,130)}}{re.sub(r'[{}]', '', test_label)}")
    if credits and config.ONSCREEN_CREDITS:
        start = max(0.0, duration - config.CREDIT_SECONDS)
        shown = credits[:3] + ([f"+ {len(credits) - 3} more credits in the caption"] if len(credits) > 3 else [])
        text = "\\N".join(re.sub(r"[{}]", "", c) for c in shown)
        lines.append(f"Dialogue: 4,{_ass_time(start)},{_ass_time(duration)},Credit,,0,0,0,,"
                     f"{{\\pos(540,300)\\fad(250,0)}}{text}")
    atomic_write_text(out_path, header + "\n".join(lines) + "\n")
    return out_path
