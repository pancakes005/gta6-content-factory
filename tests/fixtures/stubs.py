"""Local stand-ins for the Claude and ElevenLabs HTTP APIs (integration tests only).

No real API is contacted; every request is logged so tests can assert that mock mode
makes no API calls at all.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from src.mock_data import MOCK_BANK


class _Base(BaseHTTPRequestHandler):
    requests: list
    def log_message(self, *a):  # quiet
        pass

    def _send(self, data: bytes, ctype: str) -> None:
        self.send_response(200)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _claude_handler(log: list):
    state = {"n": 0}

    class H(_Base):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            log.append({"path": self.path})
            props = body["output_config"]["format"]["schema"]["properties"]
            if "ideas" in props:
                out = {"ideas": [{k: m[k] for k in ("title", "category", "premise", "hook_angle")} for m in MOCK_BANK]}
            elif "scores" in props:
                out = {"scores": [{"index": i, "hook_strength": 9 - i * .3, "curiosity_gap": 8, "originality": 7,
                                   "shareability": 8, "reason": "r"} for i in range(len(MOCK_BANK))]}
            else:
                m = MOCK_BANK[state["n"] % len(MOCK_BANK)]
                state["n"] += 1
                out = {k: m[k] for k in ("title", "script", "highlight_words", "mood", "footage_tags",
                                         "caption", "hashtags")}
            resp = {"id": "msg_stub", "type": "message", "role": "assistant", "model": body["model"],
                    "content": [{"type": "text", "text": json.dumps(out)}], "stop_reason": "end_turn",
                    "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
            self._send(json.dumps(resp).encode(), "application/json")
    return H


def _eleven_handler(log: list, audio: bytes):
    class H(_Base):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            log.append({"path": urlparse(self.path).path, "voice_settings": body.get("voice_settings")})
            self._send(audio, "audio/mpeg")
    return H


def make_voice_mp3(dest: Path, seconds: float = 34.0) -> Path:
    """Speech-like test audio: espeak-ng when installed, else filtered noise bursts."""
    wav = dest.with_suffix(".wav")
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if espeak:
        text = ("Okay, but hear me out. " * 3 + "This is a test voice for the content factory. ") * 4
        subprocess.run([espeak, "-v", "en-us", "-s", "150", "-w", str(wav), text], check=True, capture_output=True)
        src = ["-i", str(wav)]
    else:
        src = ["-f", "lavfi", "-i", f"anoisesrc=d={seconds}:a=0.3,bandpass=f=1000:w=1500,"
                                     "volume='0.5+0.5*sin(2*PI*3*t)':eval=frame"]
    subprocess.run(["ffmpeg", "-v", "error", "-y", *src, "-t", f"{seconds}", "-af", "apad",
                    "-ar", "44100", "-ac", "1", "-b:a", "128k", str(dest)], check=True)
    wav.unlink(missing_ok=True)
    return dest


class StubServers:
    def __init__(self, voice_mp3: Path) -> None:
        self.claude_log: list = []
        self.eleven_log: list = []
        self._servers = [ThreadingHTTPServer(("127.0.0.1", 0), _claude_handler(self.claude_log)),
                         ThreadingHTTPServer(("127.0.0.1", 0), _eleven_handler(self.eleven_log,
                                                                                voice_mp3.read_bytes()))]
        for s in self._servers:
            threading.Thread(target=s.serve_forever, daemon=True).start()

    @property
    def claude_url(self) -> str:
        return f"http://127.0.0.1:{self._servers[0].server_port}"

    @property
    def eleven_url(self) -> str:
        return f"http://127.0.0.1:{self._servers[1].server_port}"

    def stop(self) -> None:
        for s in self._servers:
            s.shutdown()
            s.server_close()
