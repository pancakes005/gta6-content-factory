"""Rights registry: every media asset gets a rights / permission flag.

The registry lives in assets/licenses/sources.json and has two parts:

* "sources": who owns a group of assets, under which licence, what is allowed
  (commercial use, monetization, modification), which credit line is required,
  and which folders belong to the source.
* "assets": optional per-file entries (keyed by path relative to the project root)
  with the individual asset link, a per-file licence/status (required for
  sources with "per_asset_review", e.g. music), title and sha256.

Every file under assets/{gameplay,sound_effects,music,graphics} resolves to a
`Rights` record. A file is usable in PRODUCTION only when `production_ok` is
true; otherwise `reasons` says why (pending permission, no document, test-only
placeholder, missing asset link, ...). Test/mock renders may use anything, and
are kept out of output/videos.

The registry enforces what is recorded in sources.json; it cannot verify a
licence by itself. Keep permission documents in assets/licenses/documents/.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import config
from src.utils import FactoryError, atomic_write_text, log

APPROVED = "approved"
STATUSES = {
    APPROVED: "approved for production",
    "review_required": "licence/permission not reviewed yet",
    "blocked_pending_permission": "blocked until written permission or a commercial licence is obtained",
    "revoked": "permission revoked",
    "test_only": "test placeholder - never allowed in production",
    "unregistered": "no rights record - add the file's source to assets/licenses/sources.json",
}
KIND_DIRS = {
    "gameplay": (config.GAMEPLAY_DIR, config.VIDEO_EXTENSIONS),
    "sfx": (config.SFX_DIR, config.AUDIO_EXTENSIONS),
    "music": (config.MUSIC_DIR, config.AUDIO_EXTENSIONS),
    "graphics": (config.GRAPHICS_DIR, {".png", ".jpg", ".jpeg", ".webp", ".mov", ".webm"}),
}
_RIGHT_FIELDS = ("status", "license", "license_url", "commercial_use", "monetization", "modification")


@dataclass
class Rights:
    path: str                      # absolute path
    rel: str                       # project-relative POSIX path (registry key)
    kind: str
    source_id: str | None
    source_name: str
    status: str
    license: str = ""
    license_url: str = ""
    commercial_use: bool = False
    monetization: bool = False
    modification: bool = False
    attribution_required: bool = False
    credit: str | None = None      # full credit line (caption): text - asset link (licence notice)
    credit_short: str | None = None  # on-screen form: just the credit text
    asset_url: str | None = None
    reasons: list[str] = field(default_factory=list)   # why it is NOT allowed in production

    @property
    def production_ok(self) -> bool:
        return not self.reasons

    def to_dict(self) -> dict:
        d = asdict(self)
        d["production_ok"] = self.production_ok
        return d


# --------------------------------------------------------------------------
# File facts + strict placeholder detection
# --------------------------------------------------------------------------
_NAME_MARKER = re.compile(r"placeholder|(^|[_\-. ])sample$", re.I)   # e.g. night_city_sample.mp4


class FileFacts:
    """Cached per-file facts (size, mtime, sha256, placeholder metadata tag).

    Cached in output/.cache/asset_facts.json keyed by path + size + mtime, so large
    footage is hashed at most once per change, and only when needed (ingested files
    with a recorded sha256, or files whose size equals a known placeholder)."""

    def __init__(self) -> None:
        self.path = config.CACHE_DIR / "asset_facts.json"
        try:
            self.data: dict = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.data = {}
        self._placeholders: dict[int, set[str]] | None = None

    def _entry(self, p: Path) -> dict | None:
        try:
            st = p.stat()
        except OSError:
            return None
        key = f"{p}|{st.st_size}|{st.st_mtime_ns}"
        e = self.data.get(key)
        if e is None:
            e = self.data[key] = {"size": st.st_size}
        return e

    def _save(self) -> None:
        try:
            config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.path, json.dumps(self.data))
        except OSError as exc:
            log.debug("could not save %s: %s", self.path, exc)

    def size(self, p: Path) -> int | None:
        e = self._entry(p)
        return e["size"] if e else None

    def sha256(self, p: Path) -> str | None:
        e = self._entry(p)
        if e is None:
            return None
        if "sha256" not in e:
            e["sha256"] = file_sha256(p)
            self._save()
        return e["sha256"]

    def placeholder_tag(self, p: Path) -> bool:
        e = self._entry(p)
        if e is None:
            return False
        if "tag" not in e:
            from src.utils import ffprobe_json
            try:
                tags = ffprobe_json(p).get("format", {}).get("tags", {}) or {}
                e["tag"] = any(config.PLACEHOLDER_TAG in str(v) for v in tags.values())
            except Exception:   # unreadable file: not a known placeholder; other checks decide
                e["tag"] = False
            self._save()
        return e["tag"]

    def placeholder_index(self) -> dict[int, set[str]]:
        """size -> sha256s of every known placeholder: recorded at generation time plus
        everything currently inside a _samples folder (covers samples made by older versions)."""
        if self._placeholders is None:
            idx: dict[int, set[str]] = {}
            try:
                recorded = json.loads(config.PLACEHOLDER_HASHES_FILE.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                recorded = {}
            for sha, size in recorded.items():
                idx.setdefault(int(size), set()).add(sha)
            for root in (config.GAMEPLAY_DIR, config.SFX_DIR, config.MUSIC_DIR, config.GRAPHICS_DIR):
                d = root / config.SAMPLE_SUBDIR
                if d.is_dir():
                    for f in d.rglob("*"):
                        if f.is_file() and not f.name.startswith("."):
                            idx.setdefault(f.stat().st_size, set()).add(self.sha256(f))
            self._placeholders = idx
        return self._placeholders

    def placeholder_reason(self, p: Path, rel: str) -> str | None:
        if config.SAMPLE_SUBDIR in Path(rel).parts:
            return f"inside a '{config.SAMPLE_SUBDIR}' folder"
        if _NAME_MARKER.search(p.stem):
            return "file name marks it as a sample/placeholder (rename real footage)"
        if not p.is_file():
            return None
        size = self.size(p)
        known = self.placeholder_index().get(size or -1)
        if known and self.sha256(p) in known:
            return "identical to a generated placeholder (sha256 match)"
        if p.suffix.lower() in config.VIDEO_EXTENSIONS | config.AUDIO_EXTENSIONS and self.placeholder_tag(p):
            return f"carries the {config.PLACEHOLDER_TAG} metadata tag"
        return None


def record_placeholder(path: Path) -> None:
    """Called by the sample generator: remember the placeholder's sha256 for good."""
    try:
        data = json.loads(config.PLACEHOLDER_HASHES_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    data[file_sha256(path)] = path.stat().st_size
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_text(config.PLACEHOLDER_HASHES_FILE, json.dumps(data, indent=1))
    global _REGISTRY
    if _REGISTRY is not None:
        _REGISTRY.facts._placeholders = None


def _fold(path: str) -> str:
    """Comparable form of a path: forward slashes; case-insensitive on Windows."""
    path = path.replace("\\", "/")
    return path.lower() if os.name == "nt" else path


def _folder_prefixes(folder: str) -> set[str]:
    """Prefixes a registry folder can match: project-relative ("assets/gameplay/x") or
    absolute ("/data/footage/x", "D:\\Footage\\x"). Absolute folders are also resolved, so
    Windows 8.3 short names (C:\\Users\\ANDREI~1) and letter case still match."""
    f = folder.replace("\\", "/")
    out = {_fold(f.rstrip("/") + "/"), _fold(f.strip("/") + "/")}
    if Path(folder).is_absolute():
        try:
            out.add(_fold(Path(folder).resolve().as_posix().rstrip("/") + "/"))
        except OSError:
            pass
    return out


def rel_key(path: Path | str) -> str:
    p = Path(path).resolve()
    try:
        return p.relative_to(config.ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Registry:
    def __init__(self, data: dict | None, path: Path) -> None:
        self.path = path
        self.data = data or {"version": 1, "sources": {}, "assets": {}}
        self.data.setdefault("sources", {})
        self.data.setdefault("assets", {})
        self.loaded = data is not None
        self.facts = FileFacts()

    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: Path | None = None) -> "Registry":
        path = path or config.SOURCES_FILE
        if not path.exists():
            return cls(None, path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise FactoryError(f"Rights registry {path} is not valid JSON: {exc}") from exc
        return cls(data, path)

    @property
    def sources(self) -> dict:
        return {k: v for k, v in self.data["sources"].items() if not k.startswith("_")}

    @property
    def assets(self) -> dict:
        return {k: v for k, v in self.data["assets"].items() if not k.startswith("_")}

    def problems(self) -> list[str]:
        """Structural problems in sources.json (not rights decisions)."""
        out = []
        for sid, s in self.sources.items():
            if s.get("status") not in STATUSES or s.get("status") == "unregistered":
                out.append(f"source '{sid}': unknown status {s.get('status')!r}")
            if not s.get("folders"):
                out.append(f"source '{sid}': no 'folders' listed")
        for key, a in self.assets.items():
            if a.get("source") and a["source"] not in self.sources:
                out.append(f"asset '{key}': unknown source {a['source']!r}")
            if a.get("status") and a["status"] not in STATUSES:
                out.append(f"asset '{key}': unknown status {a['status']!r}")
        return out

    # ------------------------------------------------------------------
    def _source_for(self, rel: str, entry: dict) -> tuple[str | None, dict]:
        if entry.get("source") in self.sources:
            return entry["source"], self.sources[entry["source"]]
        best, best_len = None, -1
        key = _fold(rel)
        for sid, s in self.sources.items():
            for folder in s.get("folders", []):
                for f in _folder_prefixes(folder):
                    if key.startswith(f) and len(f) > best_len:
                        best, best_len = sid, len(f)
        return best, (self.sources.get(best, {}) if best else {})

    def rights(self, path: Path | str, kind: str, monetized: bool | None = None) -> Rights:
        monetized = config.MONETIZED if monetized is None else monetized
        p = Path(path).resolve()
        rel = rel_key(p)

        why = self.facts.placeholder_reason(p, rel)
        if why:
            return Rights(path=str(p), rel=rel, kind=kind, source_id="_placeholder",
                          source_name="Generated test placeholder", status="test_only",
                          license="generated by GTA6 Content Factory (test only)",
                          reasons=[f"{STATUSES['test_only']} ({why})"])

        entry = self.data["assets"].get(rel, {})
        sid, src = self._source_for(rel, entry)
        if sid is None:
            return Rights(path=str(p), rel=rel, kind=kind, source_id=None, source_name="(none)",
                          status="unregistered", reasons=[STATUSES["unregistered"]])

        merged = {f: src.get(f) for f in _RIGHT_FIELDS}
        merged.update({f: entry[f] for f in _RIGHT_FIELDS if f in entry})
        status = merged["status"] or "review_required"
        if src.get("per_asset_review") and entry.get("status") is None:
            status = "review_required"
        attribution = src.get("attribution") or {}
        url = entry.get("url")
        r = Rights(path=str(p), rel=rel, kind=kind, source_id=sid, source_name=src.get("name", sid),
                   status=status, license=merged["license"] or "", license_url=merged["license_url"] or "",
                   commercial_use=bool(merged["commercial_use"]), monetization=bool(merged["monetization"]),
                   modification=bool(merged["modification"]),
                   attribution_required=bool(attribution.get("required")), asset_url=url)

        # ---- credit line -------------------------------------------------
        text = attribution.get("text")
        if text:
            credit = text
            if url:
                credit += f" - {url}"
            notice = attribution.get("license_notice")
            if notice:
                credit += f" ({notice})"
            r.credit = credit
            r.credit_short = text

        # ---- production decision ----------------------------------------
        reasons = []
        if kind not in src.get("kinds", [kind]):
            reasons.append(f"source '{sid}' is not licensed for {kind}")
        if status != APPROVED:
            reasons.append(f"{status}: {STATUSES.get(status, status)}"
                           + (" (each file needs its own approved entry)" if src.get("per_asset_review") else ""))
        if not r.commercial_use:
            reasons.append("commercial use not permitted")
        if monetized and not r.monetization:
            reasons.append("monetization not permitted (FACTORY_MONETIZED=true)")
        if r.attribution_required and not text:
            reasons.append("attribution required but no credit text recorded")
        if attribution.get("asset_link") == "required" and not url:
            reasons.append("individual asset link required - add \"url\" for this file in sources.json "
                           "(python main.py --ingest FILE --source ID --url URL)")
        doc = src.get("permission_document")
        if src.get("requires_permission_document") and not doc:
            reasons.append("permission document required but not recorded")
        if doc:
            d = config.ROOT / doc
            if not d.is_file():
                reasons.append(f"permission document missing: {doc}")
            elif d.stat().st_size == 0:
                reasons.append(f"permission document is empty: {doc}")
        recorded = entry.get("sha256")
        if recorded and p.is_file() and self.facts.sha256(p) != recorded:
            reasons.append("file changed since it was registered (sha256 mismatch) - check it and "
                           "re-register with --ingest")
        until = src.get("valid_until")
        if until:
            try:
                if dt.date.fromisoformat(until) < dt.date.today():
                    reasons.append(f"permission expired on {until}")
            except ValueError:
                reasons.append(f"invalid valid_until date {until!r}")
        r.reasons = reasons
        return r

    # ------------------------------------------------------------------
    def scan(self, kind: str, monetized: bool | None = None) -> list[Rights]:
        root, exts = KIND_DIRS[kind]
        if not root.exists():
            return []
        files = [f for f in sorted(root.rglob("*"))
                 if f.is_file() and f.suffix.lower() in exts and not f.name.startswith(".")]
        return [self.rights(f, kind, monetized) for f in files]

    def add_asset(self, rel: str, entry: dict) -> None:
        self.data["assets"][rel] = {**self.data["assets"].get(rel, {}), **entry}
        atomic_write_text(self.path, json.dumps(self.data, indent=2, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------
_REGISTRY: Registry | None = None


def get_registry(reload: bool = False) -> Registry:
    global _REGISTRY
    if _REGISTRY is None or reload:
        _REGISTRY = Registry.load()
        for p in _REGISTRY.problems():
            log.warning("rights registry: %s", p)
    return _REGISTRY


def collect_credits(rights: list[Rights], short: bool = False) -> list[str]:
    """Unique credit lines, in first-use order (short=True: on-screen form without links)."""
    seen: list[str] = []
    for r in rights:
        c = r.credit_short if short else r.credit
        if c and c not in seen:
            seen.append(c)
    # "Credit: GTA Town, via gtatown.com" is redundant next to
    # "Credit: GTA Town, via gtatown.com - <asset link> (...)": keep the more specific line.
    return [c for c in seen if not any(o != c and o.startswith(c + " ") for o in seen)]


def rights_for_render(shots: list[dict], audio: dict, graphic: Path | None) -> list[Rights]:
    """Rights of every asset a render uses (gameplay shots, music, SFX cues, graphic)."""
    reg = get_registry()
    out: list[Rights] = []
    seen: set[tuple[str, str]] = set()

    def add(path: str, kind: str) -> None:
        key = (str(Path(path).resolve()), kind)
        if key not in seen:
            seen.add(key)
            out.append(reg.rights(path, kind))

    for s in shots:
        add(s["path"], "gameplay")
    if graphic:
        add(str(graphic), "graphics")
    if audio.get("music"):
        add(audio["music"]["path"], "music")
    for c in audio.get("cues", []):
        add(c["path"], "sfx")
    return out
