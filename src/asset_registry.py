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
import json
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
        for sid, s in self.sources.items():
            for folder in s.get("folders", []):
                f = folder.strip("/").rstrip("/") + "/"
                if rel.startswith(f) and len(f) > best_len:
                    best, best_len = sid, len(f)
        return best, (self.sources.get(best, {}) if best else {})

    def rights(self, path: Path | str, kind: str, monetized: bool | None = None) -> Rights:
        monetized = config.MONETIZED if monetized is None else monetized
        p = Path(path).resolve()
        rel = rel_key(p)

        if config.SAMPLE_SUBDIR in Path(rel).parts:
            return Rights(path=str(p), rel=rel, kind=kind, source_id="_placeholder",
                          source_name="Generated test placeholder", status="test_only",
                          license="generated by GTA6 Content Factory (test only)",
                          reasons=[STATUSES["test_only"]])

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
        if doc and not (config.ROOT / doc).is_file():
            reasons.append(f"permission document missing: {doc}")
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
