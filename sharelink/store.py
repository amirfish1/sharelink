"""Storage for shared files: one SQLite database plus a blob directory.

Everything the CLI and the server agree on lives here: ids, slugs, expiry,
access modes, reply buttons, open counts and button taps.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

from .answers import find_items

DEFAULT_HOME = "~/.local/state/sharelink"
DEFAULT_BASE_URL = "http://127.0.0.1:8858"
DEFAULT_EXPIRY_SECONDS = 30 * 86400
MAX_BUTTONS = 3
MAX_BUTTON_LABEL = 40
MAX_TITLE = 200
MAX_FOR = 80
MAX_DESCRIPTION = 200
MAX_FILE_BYTES = 50 * 1024 * 1024

# 13 base32 chars = 65 bits of randomness; lowercase, no ambiguous padding.
_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
ID_LEN = 13
ID_RE = re.compile(rf"^[{_ID_ALPHABET}]{{{ID_LEN}}}$")
# A fixed asset uses the share URL prefix so the existing proxy can serve it.
PREVIEW_ASSET_ID = "sharecardfile"
ALLOWED_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".mp4": "video/mp4",
    ".txt": "text/plain; charset=utf-8",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
  id TEXT PRIMARY KEY,
  slug TEXT NOT NULL,
  title TEXT NOT NULL,
  made_for TEXT NOT NULL,
  filename TEXT NOT NULL,
  content_type TEXT NOT NULL,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  access TEXT NOT NULL CHECK (access IN ('link','private')),
  owner_key TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL,
  revoked_at REAL,
  external_origins TEXT NOT NULL DEFAULT '[]',
  buttons TEXT NOT NULL DEFAULT '[]',
  opens INTEGER NOT NULL DEFAULT 0,
  last_open_at REAL,
  description TEXT NOT NULL DEFAULT '',
  parent_id TEXT NOT NULL DEFAULT '',
  preview_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS taps (
  file_id TEXT NOT NULL,
  option INTEGER NOT NULL,
  label TEXT NOT NULL,
  first_at REAL NOT NULL,
  last_at REAL NOT NULL,
  count INTEGER NOT NULL DEFAULT 1,
  note TEXT NOT NULL DEFAULT '',
  seen_at REAL,
  PRIMARY KEY (file_id, option)
);
CREATE TABLE IF NOT EXISTS answer_items (
  file_id TEXT NOT NULL,
  item TEXT NOT NULL,
  PRIMARY KEY (file_id, item)
);
CREATE TABLE IF NOT EXISTS answers (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  file_id TEXT NOT NULL,
  item TEXT NOT NULL,
  answer TEXT NOT NULL CHECK (answer IN ('ok','question','clear')),
  note TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL,
  seen_at REAL
);
CREATE INDEX IF NOT EXISTS answers_file ON answers (file_id, item, seq);
"""


class ShareError(Exception):
    pass


def home_dir() -> Path:
    return Path(os.environ.get("SHARELINK_HOME") or DEFAULT_HOME).expanduser()


def base_url() -> str:
    return (os.environ.get("SHARELINK_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def new_id() -> str:
    while True:
        candidate = "".join(secrets.choice(_ID_ALPHABET) for _ in range(ID_LEN))
        if candidate != PREVIEW_ASSET_ID:
            return candidate


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return (slug or "file")[:60].rstrip("-")


def parse_expiry(value: str | None, now: float | None = None) -> float | None:
    """'30d', '12h', '90m', '2w', 'never' -> absolute epoch seconds (None = never)."""
    now = time.time() if now is None else now
    if value is None or value == "":
        return now + DEFAULT_EXPIRY_SECONDS
    value = value.strip().lower()
    if value in {"never", "none", "0"}:
        return None
    m = re.fullmatch(r"(\d+)\s*([mhdw])", value)
    if not m:
        raise ShareError(f"bad --expires {value!r}: use e.g. 30d, 12h, 2w or never")
    n = int(m.group(1))
    unit = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}[m.group(2)]
    if n <= 0 or n * unit > 3650 * 86400:
        raise ShareError("--expires must be between 1 minute and 10 years, or never")
    return now + n * unit


def normalize_origin(value: str) -> str:
    parts = urlsplit(value.strip())
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or parts.query:
        raise ShareError(f"external service must be an https origin like https://example.com, got {value!r}")
    host = parts.hostname.lower()
    if not re.fullmatch(r"[a-z0-9.-]+", host) or ".." in host:
        raise ShareError(f"bad external service host {host!r}")
    if host == urlsplit(base_url()).hostname:
        raise ShareError("a shared file may not contact the share server itself")
    port = f":{parts.port}" if parts.port else ""
    return f"https://{host}{port}"


# --------------------------------------------------------------------------
# Public-safety check: refuse files that obviously carry secrets.
# --------------------------------------------------------------------------

_SECRET_PATTERNS: list[tuple[str, re.Pattern[bytes]]] = [
    ("private key block", re.compile(rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----")),
    ("AWS access key", re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("Stripe secret key", re.compile(rb"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("Stripe webhook secret", re.compile(rb"\bwhsec_[A-Za-z0-9]{20,}\b")),
    ("Anthropic API key", re.compile(rb"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI API key", re.compile(rb"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}")),
    ("Slack token", re.compile(rb"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Google API key", re.compile(rb"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Twilio auth/API key", re.compile(rb"\bSK[0-9a-f]{32}\b")),
    ("Resend API key", re.compile(rb"\bre_[A-Za-z0-9]{8,}_[A-Za-z0-9]{16,}\b")),
    ("Supabase service key", re.compile(rb"\bsb_secret_[A-Za-z0-9_\-]{20,}")),
    ("JWT", re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("password assignment", re.compile(rb"(?i)\b(?:password|passwd|api[_-]?key|secret[_-]?key|auth[_-]?token)\s*[:=]\s*[\"']?[^\s\"'<>{}]{8,}")),
    ("URL with embedded credentials", re.compile(rb"\b[a-z][a-z0-9+.-]*://[^/\s:@\"']+:[^/\s@\"']{6,}@")),
]
# Data URIs (embedded audio/images) are long base64 runs that can collide with
# token shapes by chance; blank them out before scanning.
_DATA_URI_RE = re.compile(rb"data:[a-z0-9.+/-]+(?:;[a-z0-9=.+-]+)*;base64,[A-Za-z0-9+/=\s]+", re.I)


def find_secrets(data: bytes) -> list[str]:
    """Return a sorted list of secret kinds found (never the values)."""
    text = _DATA_URI_RE.sub(b"data:", data)
    found = {name for name, pat in _SECRET_PATTERNS if pat.search(text)}
    return sorted(found)


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------


@dataclass
class SharedFile:
    id: str
    slug: str
    title: str
    made_for: str
    filename: str
    content_type: str
    size: int
    sha256: str
    access: str
    owner_key: str
    created_at: float
    expires_at: float | None
    revoked_at: float | None
    external_origins: list[str] = field(default_factory=list)
    buttons: list[str] = field(default_factory=list)
    opens: int = 0
    last_open_at: float | None = None
    description: str = ""
    parent_id: str = ""  # set on a link-preview image; points at the page it previews
    preview_id: str = ""  # the page's link-preview image, if any

    @property
    def path(self) -> str:
        return f"/{self.id}-{self.slug}"

    def url(self, base: str | None = None) -> str:
        return (base or base_url()) + self.path

    def owner_url(self, base: str | None = None) -> str:
        return f"{self.url(base)}?k={self.owner_key}"

    def status(self, now: float | None = None) -> str:
        now = time.time() if now is None else now
        if self.revoked_at:
            return "revoked"
        if self.expires_at is not None and self.expires_at <= now:
            return "expired"
        return "live"

    @property
    def is_html(self) -> bool:
        return self.content_type.startswith("text/html")


def _row_to_file(row: sqlite3.Row) -> SharedFile:
    d = dict(row)
    d["external_origins"] = json.loads(d["external_origins"] or "[]")
    d["buttons"] = json.loads(d["buttons"] or "[]")
    return SharedFile(**d)


class Store:
    def __init__(self, home: Path | str | None = None) -> None:
        self.home = Path(home).expanduser() if home else home_dir()
        self.blobs = self.home / "blobs"
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.blobs.mkdir(exist_ok=True, mode=0o700)
        self.db_path = self.home / "share.sqlite3"
        with self._connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.db_path, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            with db:  # commit, or roll back on an error
                yield db
        finally:
            db.close()

    def blob_path(self, f: SharedFile) -> Path:
        return self.blobs / f.id

    # -- publish ----------------------------------------------------------
    def publish(
        self,
        src: Path,
        *,
        title: str,
        made_for: str,
        expires: str | None = None,
        private: bool = False,
        buttons: list[str] | None = None,
        external_origins: list[str] | None = None,
        slug: str | None = None,
        description: str = "",
        parent_id: str = "",
        now: float | None = None,
    ) -> SharedFile:
        now = time.time() if now is None else now
        src = Path(src).expanduser()
        if not src.is_file():
            raise ShareError(f"no such file: {src}")
        ext = src.suffix.lower()
        if ext not in ALLOWED_TYPES:
            raise ShareError(f"unsupported file type {ext or '(none)'}; allowed: {', '.join(sorted(ALLOWED_TYPES))}")
        size = src.stat().st_size
        if size == 0:
            raise ShareError("file is empty")
        if size > MAX_FILE_BYTES:
            raise ShareError(f"file is {size} bytes; the limit is {MAX_FILE_BYTES}")
        data = src.read_bytes()
        leaks = find_secrets(data)
        if leaks:
            raise ShareError("refusing to publish: file looks like it contains " + ", ".join(leaks))
        title = " ".join(str(title or "").split())[:MAX_TITLE] or src.stem
        made_for = " ".join(str(made_for or "").split())[:MAX_FOR]
        if not made_for:
            raise ShareError("--for is required (who the file is made for)")
        description = " ".join(str(description or "").split())[:MAX_DESCRIPTION]
        if find_secrets(f"{title}\n{made_for}\n{description}".encode()):
            raise ShareError("refusing to publish: title, --for or --description looks like a secret")
        btns = [" ".join(b.split())[:MAX_BUTTON_LABEL] for b in (buttons or []) if b and b.strip()]
        if len(btns) > MAX_BUTTONS:
            raise ShareError(f"at most {MAX_BUTTONS} reply buttons")
        if len(set(b.lower() for b in btns)) != len(btns):
            raise ShareError("reply button labels must be distinct")
        items = self._page_items(ALLOWED_TYPES[ext], data)
        origins = sorted({normalize_origin(o) for o in (external_origins or [])})
        rec = SharedFile(
            id=new_id(),
            slug=slugify(slug or title),
            title=title,
            made_for=made_for,
            filename=src.name[:120],
            content_type=ALLOWED_TYPES[ext],
            size=size,
            sha256=hashlib.sha256(data).hexdigest(),
            access="private" if private else "link",
            owner_key=secrets.token_urlsafe(24),
            created_at=now,
            expires_at=parse_expiry(expires, now),
            revoked_at=None,
            external_origins=origins,
            buttons=btns,
            description=description,
            parent_id=parent_id,
        )
        tmp = self.blobs / f".{rec.id}.tmp"
        tmp.write_bytes(data)
        os.chmod(tmp, 0o600)
        tmp.replace(self.blob_path(rec))
        with self._connect() as db:
            db.execute(
                "INSERT INTO files (id,slug,title,made_for,filename,content_type,size,sha256,access,owner_key,"
                "created_at,expires_at,revoked_at,external_origins,buttons,"
                "opens,last_open_at,description,parent_id,preview_id) VALUES (:id,:slug,:title,:made_for,"
                ":filename,:content_type,:size,:sha256,:access,:owner_key,:created_at,:expires_at,:revoked_at,"
                ":external_origins,:buttons,:opens,:last_open_at,"
                ":description,:parent_id,:preview_id)",
                {
                    **rec.__dict__,
                    "external_origins": json.dumps(rec.external_origins),
                    "buttons": json.dumps(rec.buttons),
                },
            )
        self.allow_answers(rec.id, items)
        return rec

    def replace(self, file_id: str, src: Path) -> SharedFile:
        """Swap the bytes behind a live link; the URL, buttons, opens and taps stay."""
        f = self.resolve(file_id)
        if f.status() != "live":
            raise ShareError(f"link is {f.status()}; publish a new one")
        src = Path(src).expanduser()
        if not src.is_file():
            raise ShareError(f"no such file: {src}")
        if ALLOWED_TYPES.get(src.suffix.lower()) != f.content_type:
            raise ShareError(f"replacement must be the same type as the link ({f.content_type})")
        size = src.stat().st_size
        if size == 0:
            raise ShareError("file is empty")
        if size > MAX_FILE_BYTES:
            raise ShareError(f"file is {size} bytes; the limit is {MAX_FILE_BYTES}")
        data = src.read_bytes()
        leaks = find_secrets(data)
        if leaks:
            raise ShareError("refusing to publish: file looks like it contains " + ", ".join(leaks))
        items = self._page_items(f.content_type, data)
        tmp = self.blobs / f".{f.id}.tmp"
        tmp.write_bytes(data)
        os.chmod(tmp, 0o600)
        tmp.replace(self.blob_path(f))
        with self._connect() as db:
            db.execute("UPDATE files SET size=?, sha256=?, filename=? WHERE id=?",
                       (size, hashlib.sha256(data).hexdigest(), src.name[:120], f.id))
        self.allow_answers(f.id, items)
        return self.get(f.id)  # type: ignore[return-value]

    # -- read -------------------------------------------------------------
    def get(self, file_id: str) -> SharedFile | None:
        file_id = file_id.strip().lower()
        if "-" in file_id:
            file_id = file_id.split("-", 1)[0]
        if not ID_RE.match(file_id):
            return None
        with self._connect() as db:
            row = db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        return _row_to_file(row) if row else None

    def resolve(self, ref: str) -> SharedFile:
        """Accept an id, an id-slug, or a full URL."""
        ref = ref.strip()
        if "://" in ref:
            ref = urlsplit(ref).path.strip("/").split("/", 1)[0]
        f = self.get(ref)
        if not f:
            raise ShareError(f"no shared file {ref!r}")
        return f

    def list(self, include_dead: bool = False) -> list[SharedFile]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM files ORDER BY created_at DESC").fetchall()
        files = [_row_to_file(r) for r in rows if not r["parent_id"]]
        return files if include_dead else [f for f in files if f.status() == "live"]

    def taps(self, file_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM taps WHERE file_id=? ORDER BY option", (file_id,)).fetchall()
        return [dict(r) for r in rows]

    # -- per-item answers ---------------------------------------------------
    @staticmethod
    def _page_items(content_type: str, data: bytes) -> list[str]:
        items = find_items(data) if content_type.startswith("text/html") else []
        if len(items) > 100 or any(not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", i) for i in items):
            raise ShareError("data-share-answer: up to 100 ids, each 1-40 letters, digits, dots, dashes or underscores")
        return items

    def allow_answers(self, file_id: str, items: list[str]) -> None:
        """Set which items on the page take an answer. History is kept when an item is dropped."""
        with self._connect() as db:
            db.execute("DELETE FROM answer_items WHERE file_id=?", (file_id,))
            db.executemany("INSERT INTO answer_items VALUES (?,?)", [(file_id, i) for i in items])

    def answer_items(self, file_id: str) -> set[str]:
        with self._connect() as db:
            return {r[0] for r in db.execute("SELECT item FROM answer_items WHERE file_id=?", (file_id,))}

    def record_answer(self, file_id: str, item: str, answer: str, note: str = "") -> int:
        with self._connect() as db:
            return db.execute("INSERT INTO answers (file_id,item,answer,note,at) VALUES (?,?,?,?,?)",
                              (file_id, item, answer, note, time.time())).lastrowid

    def answers(self, file_id: str, history: bool = False) -> list[dict[str, Any]]:
        """Latest answer per item (cleared ones left out), or every answer ever given."""
        latest = "" if history else (" AND answer!='clear' AND seq IN "
                                     "(SELECT MAX(seq) FROM answers WHERE file_id=? GROUP BY item)")
        with self._connect() as db:
            rows = db.execute("SELECT * FROM answers WHERE file_id=?" + latest + " ORDER BY seq",
                              (file_id,) if history else (file_id, file_id)).fetchall()
        return [dict(r) for r in rows]

    # -- mutate -----------------------------------------------------------
    def revoke(self, file_id: str, now: float | None = None) -> SharedFile:
        f = self.resolve(file_id)
        with self._connect() as db:
            db.execute("UPDATE files SET revoked_at=COALESCE(revoked_at, ?) WHERE id=? OR parent_id=?",
                       (now or time.time(), f.id, f.id))
        return self.resolve(f.id)

    def delete(self, file_id: str) -> SharedFile:
        """Revoke and remove the bytes; keep the row so the link answers 410."""
        f = self.revoke(file_id)
        for target in [f, *self.children(f.id)]:
            try:
                self.blob_path(target).unlink()
            except FileNotFoundError:
                pass
        return f

    def children(self, file_id: str) -> list[SharedFile]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM files WHERE parent_id=?", (file_id,)).fetchall()
        return [_row_to_file(r) for r in rows]

    def attach_preview(self, page: SharedFile, image: Path, *,
                       private_title: str = "", private_description: str = "") -> SharedFile:
        """Publish ``image`` as the page's link-preview card (same access and expiry)."""
        private = page.access == "private"
        supported = page.is_html or page.content_type in ("application/pdf", "video/mp4")
        if private and not (supported and private_title.strip() and private_description.strip()):
            raise ShareError("private HTML, PDF or MP4 cards require explicit preview title and description")
        if not private and (private_title or private_description):
            raise ShareError("private card options require a private link")
        if Path(image).suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise ShareError("preview image must be .png or .jpg")
        old = page.preview_id
        prev = self.publish(image, title=private_title or f"Preview: {page.title}", private=private,
                            description=private_description, made_for=page.made_for, expires="never",
                            slug="preview", parent_id=page.id)
        with self._connect() as db:
            db.execute("UPDATE files SET expires_at=? WHERE id=?", (page.expires_at, prev.id))
            db.execute("UPDATE files SET preview_id=? WHERE id=?", (prev.id, page.id))
            if old:
                db.execute("UPDATE files SET revoked_at=? WHERE id=?", (time.time(), old))
        if old:
            try:
                (self.blobs / old).unlink()
            except FileNotFoundError:
                pass
        return self.resolve(page.id)

    def set_access(self, file_id: str, private: bool) -> SharedFile:
        f = self.resolve(file_id)
        with self._connect() as db:
            db.execute("UPDATE files SET access=? WHERE id=?", ("private" if private else "link", f.id))
            if f.preview_id and (private or f.access == "private"):
                db.execute("UPDATE files SET preview_id='' WHERE id=?", (f.id,))
                db.execute("UPDATE files SET revoked_at=?, preview_id='' WHERE id=?", (time.time(), f.preview_id))
        return self.resolve(f.id)

    def set_expiry(self, file_id: str, expires: str) -> SharedFile:
        f = self.resolve(file_id)
        with self._connect() as db:
            db.execute("UPDATE files SET expires_at=? WHERE id=? OR parent_id=?", (parse_expiry(expires), f.id, f.id))
        return self.resolve(f.id)

    def record_open(self, file_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE files SET opens=opens+1, last_open_at=? WHERE id=?", (time.time(), file_id))

    def record_tap(self, file_id: str, option: int, label: str, note: str = "") -> bool:
        """Record a tap. Returns True only for the first tap of this option."""
        now = time.time()
        with self._connect() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO taps (file_id, option, label, first_at, last_at, note) VALUES (?,?,?,?,?,?)",
                (file_id, option, label, now, now, note),
            )
            if cur.rowcount == 1:
                return True
            db.execute("UPDATE taps SET count=count+1, last_at=? WHERE file_id=? AND option=?", (now, file_id, option))
            return False

    # -- replies ------------------------------------------------------------
    def replies(self, file_id: str | None = None, new_only: bool = False) -> list[dict[str, Any]]:
        """Button taps and per-item answers, oldest first."""
        where = "(:id IS NULL OR r.file_id=:id)" + (" AND r.seen_at IS NULL" if new_only else "")
        out: list[dict[str, Any]] = []
        with self._connect() as db:
            for r in db.execute(f"SELECT r.*, f.title, f.made_for, f.slug FROM taps r JOIN files f ON f.id=r.file_id WHERE {where}", {"id": file_id}):
                out.append({"kind": "button", "file_id": r["file_id"], "title": r["title"], "made_for": r["made_for"],
                            "at": r["first_at"], "label": r["label"], "note": r["note"], "key": r["option"]})
            for r in db.execute(f"SELECT r.*, f.title, f.made_for, f.slug FROM answers r JOIN files f ON f.id=r.file_id WHERE {where}", {"id": file_id}):
                out.append({"kind": r["answer"], "file_id": r["file_id"], "title": r["title"], "made_for": r["made_for"],
                            "at": r["at"], "item": r["item"], "note": r["note"], "key": r["seq"]})
        return sorted(out, key=lambda r: r["at"])

    def mark_seen(self, replies: list[dict[str, Any]]) -> None:
        now = time.time()
        with self._connect() as db:
            for r in replies:
                if r["kind"] == "button":
                    db.execute("UPDATE taps SET seen_at=? WHERE file_id=? AND option=?", (now, r["file_id"], r["key"]))
                else:
                    db.execute("UPDATE answers SET seen_at=? WHERE seq=?", (now, r["key"]))

