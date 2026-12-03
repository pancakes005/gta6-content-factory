"""Shared helpers: logging, FFmpeg/FFprobe wrappers, safe file writes."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from tqdm import tqdm

log = logging.getLogger("factory")


class FactoryError(RuntimeError):
    """Base error for pipeline failures that should be reported cleanly."""


class FatalError(FactoryError):
    """Errors that will fail every video (bad API key, no quota): stop the batch."""


class FFmpegError(FactoryError):
    pass


# --------------------------------------------------------------------------
# Windows-safe console output
# --------------------------------------------------------------------------
# On Windows, a PIPED or redirected stdout/stderr (CI, tests, `> log.txt`) uses the
# locale code page (usually cp1252), which cannot encode the status symbols below.
# Consoles that can encode them keep them; anything else gets ASCII equivalents.
_ASCII_FALLBACK = str.maketrans({
    "✓": "OK", "✗": "X", "━": "=", "⚠": "!", "•": "*", "→": "->", "←": "<-", "…": "...",
    "—": "-", "–": "-", "“": '"', "”": '"', "‘": "'", "’": "'", "≥": ">=", "≤": "<=", "×": "x",
    "█": "#", "▏": "|", "👇": "", "👀": "", "️": "",
})


def console_text(text: str, encoding: str | None) -> str:
    """`text` if the stream encoding can represent it, else an ASCII-safe version."""
    enc = encoding or "utf-8"
    try:
        text.encode(enc)
        return text
    except (UnicodeEncodeError, LookupError):
        safe = text.translate(_ASCII_FALLBACK)
        try:
            return safe.encode(enc, errors="replace").decode(enc)
        except LookupError:
            return safe.encode("ascii", errors="replace").decode("ascii")


class _SafeStream:
    """Wraps sys.stdout/sys.stderr: every write is made encodable for the stream."""

    def __init__(self, stream) -> None:
        self._stream = stream

    def write(self, s: str) -> int:
        return self._stream.write(console_text(s, getattr(self._stream, "encoding", None)))

    def __getattr__(self, name):
        return getattr(self._stream, name)


def install_safe_console() -> None:
    """Idempotent. Call before anything prints (main() does)."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None or isinstance(stream, _SafeStream):
            continue
        if console_text("✓✗━⚠•", getattr(stream, "encoding", None)) != "✓✗━⚠•":
            setattr(sys, name, _SafeStream(stream))


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------
def setup_logging(log_file: Path | None = None, verbose: bool = False) -> None:
    install_safe_console()
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):
        root.removeHandler(h)

    class TqdmHandler(logging.Handler):
        def emit(self, record):
            try:
                tqdm.write(self.format(record))
            except Exception:  # pragma: no cover
                self.handleError(record)

    console = TqdmHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(console)

    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(fh)

    # Quiet noisy libraries
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic", "elevenlabs", "faster_whisper", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------
def slugify(text: str, max_len: int = 48) -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return (text[:max_len].rstrip("-")) or "video"


def unique_path(path: Path) -> Path:
    """Return `path`, or `name_v2.ext`, `name_v3.ext`... if it already exists.

    Guarantees existing files are never overwritten.
    """
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    n = 2
    while True:
        candidate = path.with_name(f"{stem}_v{n}{suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False))


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("Could not read %s (%s); using default", path, exc)
        return default


def safe_move(src: Path, dest: Path) -> Path:
    """Move src to dest without overwriting anything. Returns final path."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    final = unique_path(dest)
    shutil.move(str(src), str(final))
    return final


# --------------------------------------------------------------------------
# Retry
# --------------------------------------------------------------------------
def retry(fn: Callable[[], Any], *, attempts: int, retry_on: tuple[type[BaseException], ...],
          what: str, base_delay: float = 2.0) -> Any:
    """Call fn(), retrying on the given exception types with exponential backoff."""
    last: BaseException | None = None
    for i in range(1, attempts + 1):
        try:
            return fn()
        except retry_on as exc:  # type: ignore[misc]
            last = exc
            if i == attempts:
                break
            delay = base_delay * (2 ** (i - 1))
            log.warning("  %s failed (attempt %d/%d): %s - retrying in %.0fs",
                        what, i, attempts, exc, delay)
            time.sleep(delay)
    assert last is not None
    raise last


# --------------------------------------------------------------------------
# FFmpeg / FFprobe
# --------------------------------------------------------------------------
def check_binary(name: str) -> str | None:
    return shutil.which(name)


def ffprobe_json(path: Path) -> dict:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
           "-show_streams", str(path)]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise FFmpegError(f"ffprobe failed for {path}: {res.stderr.strip()[:300]}")
    return json.loads(res.stdout)


def media_duration(path: Path) -> float:
    info = ffprobe_json(path)
    dur = info.get("format", {}).get("duration")
    if dur is None:
        for s in info.get("streams", []):
            if s.get("duration"):
                dur = s["duration"]
                break
    if dur is None or dur == "N/A":
        size = path.stat().st_size if path.exists() else 0
        raise FFmpegError(f"Could not determine duration of {path} ({size} bytes): the file has no "
                          f"decodable audio/video (e.g. a WAV containing only a header)")
    return float(dur)


def run_ffmpeg(args: Sequence[str], *, duration: float | None = None, desc: str | None = None,
               show_progress: bool = False, cwd: Path | None = None) -> None:
    """Run ffmpeg. With show_progress and a known duration, draws a tqdm bar."""
    # "warning" keeps the filter/option messages that explain a failure (with
    # "error" FFmpeg often only says "Invalid argument"). Output is captured,
    # never shown unless the command fails.
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "level+warning"]
    if show_progress and duration:
        cmd += ["-progress", "pipe:1", "-nostats"]
    cmd += list(args)
    log.debug("ffmpeg %s", " ".join(_quote(a) for a in args))

    if not (show_progress and duration):
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
        if res.returncode != 0:
            _ffmpeg_failed(cmd, res.stderr, res.returncode, desc, cwd)
        return

    stderr_lines: list[str] = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          encoding="utf-8", errors="replace",
                          cwd=cwd) as proc:
        import threading

        def _drain():
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_lines.append(line)

        t = threading.Thread(target=_drain, daemon=True)
        t.start()
        total = round(duration, 1)
        with tqdm(total=total, desc=desc or "render", unit="s", leave=False,
                  bar_format="{desc:<22} {percentage:3.0f}%|{bar}| {n:.1f}/{total:.1f}s "
                             "[{elapsed}<{remaining}]") as bar:
            assert proc.stdout is not None
            for line in proc.stdout:
                key, _, value = line.strip().partition("=")
                if key in ("out_time_us", "out_time_ms") and value.isdigit():
                    secs = min(int(value) / 1_000_000, total)
                    bar.update(max(0.0, round(secs - bar.n, 2)))
                elif key == "progress" and value == "end":
                    bar.update(max(0.0, total - bar.n))
        proc.wait()
        t.join(timeout=2)
        if proc.returncode != 0:
            _ffmpeg_failed(cmd, "".join(stderr_lines), proc.returncode, desc, cwd)


_ERROR_HINT = re.compile(r"\[(error|fatal|panic)\]|error|invalid|failed|no such|unable|cannot|not found|"
                         r"unknown|too many|mismatch", re.I)


def _ffmpeg_failed(cmd: Sequence[str], stderr: str, code: int, desc: str | None, cwd: Path | None) -> None:
    """Save the COMPLETE command + stderr to output/logs/ffmpeg/ and raise with the key lines.

    The filter graph is echoed back by FFmpeg on some errors and used to push the real
    message out of a truncated tail; now nothing is cut and the lines that explain the
    failure are pulled to the front of the exception message.
    """
    import shlex
    import config  # local import: config does not depend on utils, avoids a cycle at import time

    stderr = stderr or ""
    report = None
    try:
        folder = config.LOGS_DIR / "ffmpeg"
        folder.mkdir(parents=True, exist_ok=True)
        report = unique_path(folder / f"{time.strftime('%Y%m%d_%H%M%S')}_{slugify(desc or 'ffmpeg', 40)}.log")
        report.write_text(
            f"description: {desc}\nexit code: {code}\ncwd: {cwd or os.getcwd()}\n\n"
            f"command (argv, JSON):\n{json.dumps(list(cmd), ensure_ascii=False, indent=1)}\n\n"
            f"command (POSIX shell):\n{shlex.join(cmd)}\n\n"
            f"---- full stderr ----\n{stderr}", encoding="utf-8")
    except OSError as exc:  # never let the error report hide the FFmpeg error itself
        log.debug("could not write ffmpeg error report: %s", exc)
        report = None
    log.debug("ffmpeg failed (%s), exit %s, full stderr:\n%s", desc, code, stderr)

    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    key = [ln for ln in lines if _ERROR_HINT.search(ln) and len(ln) < 400] or lines[-8:]
    summary = "\n".join(f"  {ln if len(ln) < 400 else ln[:400] + ' ...'}" for ln in key[-12:])
    where = f"\n  full command + stderr saved to: {report}" if report else ""
    # report path first: callers may shorten long messages (batch state keeps 500 chars)
    raise FFmpegError(f"ffmpeg failed ({desc or 'command'}, exit {code}){where}\n{summary}")


def _quote(a: str) -> str:
    return f'"{a}"' if (" " in a or ";" in a) else a


def escape_filter_path(path: Path) -> str:
    """Escape a path for use inside an FFmpeg filtergraph option value."""
    s = str(path).replace("\\", "/")
    for ch in (":", "'", ",", "[", "]", ";"):
        s = s.replace(ch, "\\" + ch)
    return s


def chunks(seq: Iterable[Any], n: int):
    buf: list[Any] = []
    for x in seq:
        buf.append(x)
        if len(buf) == n:
            yield buf
            buf = []
    if buf:
        yield buf
