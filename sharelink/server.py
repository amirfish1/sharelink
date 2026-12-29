"""The web server that people's browsers reach, through Caddy or nginx.

Runs as an unprivileged user on loopback. It only reads shared files and
records replies; publishing, revoking and listing happen through
`sharelink-admin`, which writes the same SQLite store directly. There is
no admin API on the network.

Routes
  GET  /<id>-<slug>          page chrome + sandboxed iframe (HTML) or the file itself
  GET  /<id>-<slug>/raw      the HTML artifact, under a sandbox CSP
  POST /<id>-<slug>/reply    {"option": n} or {"label": "..."} -> records a tap
  GET  /robots.txt, /healthz
"""
from __future__ import annotations

import argparse
import hmac
import html
import ipaddress
import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .answers import WIDGET
from .store import PREVIEW_ASSET_ID, SharedFile, Store, base_url



def _timezone():
    """Dates on pages use the owner's time zone (set at install), else UTC."""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(os.environ.get("SHARELINK_TZ") or "UTC")
    except Exception:  # noqa: BLE001 - no tzdata, or an unknown name
        return timezone.utc


TZ = _timezone()
COMMON_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
PREVIEW_IMAGE_HEADERS = {
    "Cross-Origin-Resource-Policy": "cross-origin",
    "Access-Control-Allow-Origin": "*",
}
PRIVATE_PREVIEW_ROUTE = f"/{PREVIEW_ASSET_ID}-private-v1"
PRIVATE_PREVIEW_IMAGE = Path(__file__).with_name("private-preview.jpg")
# Fetch directives that an allow-listed external service is added to.
_FETCH_DIRECTIVES = ("script-src", "style-src", "img-src", "media-src", "font-src", "connect-src")

# Tap limits: per client IP and per file, sliding windows.
IP_TAP_LIMIT = (6, 600)  # 6 taps / 10 min
FILE_TAP_LIMIT = (20, 3600)  # 20 taps / hour
MAX_POST_BYTES = 1024
MAX_ANSWER_BYTES = 4096  # a 500-character question can take 4 bytes a character
MAX_ANSWER_CHARS = 500
IP_ANSWER_LIMIT = (60, 600)  # one office shares an address and answers a whole list
FILE_ANSWER_LIMIT = (200, 3600)
MAX_NOTE_CHARS = 240
# Link-preview fetchers (WhatsApp, iMessage, Slack, ...): served normally, not counted as opens.
_PREVIEW_BOTS = re.compile(
    r"WhatsApp|facebookexternalhit|Facebot|Twitterbot|Slackbot|TelegramBot|Discordbot|LinkedInBot|"
    r"Applebot|SkypeUriPreview|Iframely|redditbot|Google-PageRenderer|bingbot|Googlebot",
    re.I,
)


def _preview_vary(f: SharedFile) -> str:
    if f.access == "private":
        if f.content_type == "application/pdf":
            return "User-Agent"
        if f.content_type == "video/mp4" and f.preview_id:
            return "User-Agent, Accept, Sec-Fetch-Dest, Sec-Fetch-Mode"
    return ""


def _frame_ancestors(base: str) -> str:
    """frame-ancestors value: `base` ('self' or 'none') plus any https origins
    in SHARELINK_FRAME_ANCESTORS (space-separated), e.g. the owner's private
    dashboard origin so it can show share links in a plain iframe."""
    extra = [o for o in os.environ.get("SHARELINK_FRAME_ANCESTORS", "").split()
             if re.fullmatch(r"https://[a-z0-9.-]+(:\d{1,5})?", o)]
    if not extra:
        return base
    return " ".join(extra) if base == "'none'" else " ".join([base, *extra])


def artifact_csp(f: SharedFile) -> str:
    """CSP for an untrusted HTML artifact: inline code and data:/blob: media
    work, every network request is blocked unless the origin was allow-listed
    at publish time. `sandbox` without allow-same-origin gives the document an
    opaque origin, so it can never read cookies or call this host's APIs."""
    extra = " ".join(f.external_origins)
    base = {
        "default-src": "'none'",
        "script-src": "'unsafe-inline' 'unsafe-eval' data: blob:",
        "style-src": "'unsafe-inline' data:",
        "img-src": "data: blob:",
        "media-src": "data: blob:",
        "font-src": "data:",
        "connect-src": "'none'" if not extra else "",
        "worker-src": "blob:",
        "frame-src": "'none'",
        "object-src": "'none'",
        "form-action": "'none'",
        "base-uri": "'none'",
        "frame-ancestors": _frame_ancestors("'self'"),
    }
    parts = []
    for k, v in base.items():
        if extra and k in _FETCH_DIRECTIVES:
            v = f"{v} {extra}".strip()
        parts.append(f"{k} {v}")
    parts.append("sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals")
    return "; ".join(parts)


def chrome_csp(nonce: str) -> str:
    return (
        "default-src 'none'; "
        f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "img-src data:; frame-src 'self'; connect-src 'self'; "
        "form-action 'none'; base-uri 'none'; frame-ancestors " + _frame_ancestors("'none'")
    )


def direct_csp(f: SharedFile) -> str:
    if f.content_type == "application/pdf":
        # Chrome's PDF viewer refuses to run inside a CSP sandbox.
        return "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; frame-ancestors " + _frame_ancestors("'self'")
    if f.content_type == "video/mp4":
        # Native video documents fetch the same URL again for media ranges.
        # A sandbox gives that request an opaque origin and also breaks
        # WebKit's player controls. Keep CORP and scripts locked down.
        return ("default-src 'none'; media-src 'self'; style-src 'unsafe-inline'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors " + _frame_ancestors("'self'"))
    return ("default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; "
            "frame-ancestors " + _frame_ancestors("'self'") + "; sandbox")


def fmt_date(ts: float | None) -> str:
    if ts is None:
        return "never"
    d = datetime.fromtimestamp(ts, TZ)
    return f"{d:%b} {d.day}, {d.year}"


def fmt_size(n: int) -> str:
    for unit in ("bytes", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} bytes"


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: tuple[int, int], now: float | None = None) -> bool:
        count, window = limit
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= count:
                return False
            q.append(now)
            if len(self._hits) > 50_000:  # bound memory under abuse
                self._hits = defaultdict(deque, {k: v for k, v in self._hits.items() if v})
            return True


def clean_note(value, limit: int = 240) -> str:
    """A page may attach one short line to a tap (e.g. what was ticked). Untrusted visitor text."""
    if not isinstance(value, str):
        return ""
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    return text.replace('"', "'")[:limit]


class Handler(BaseHTTPRequestHandler):
    server_version = "sharelink"
    sys_version = ""
    store: Store
    limiter: RateLimiter
    trust_proxy = False  # set when listening on a private address for a proxy in a container

    # quiet, no IPs in logs
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        if os.environ.get("SHARELINK_ACCESS_LOG"):
            super().log_message(format, *args)

    # -- helpers ------------------------------------------------------------
    def client_ip(self) -> str:
        peer = self.client_address[0] if self.client_address else ""
        fwd = self.headers.get("X-Forwarded-For", "")
        if fwd and (peer in ("127.0.0.1", "::1") or self.trust_proxy):
            return fwd.split(",")[-1].strip()
        return peer

    def send(self, status: int, body: bytes, ctype: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for k, v in {**COMMON_HEADERS, **(headers or {})}.items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status: int, obj: dict) -> None:
        self.send(status, json.dumps(obj).encode(), "application/json", {"Content-Security-Policy": "default-src 'none'"})

    def send_message_page(self, status: int, heading: str, detail: str) -> None:
        nonce = secrets.token_urlsafe(12)
        body = MESSAGE_PAGE.format(nonce=nonce, heading=html.escape(heading), detail=html.escape(detail))
        self.send(status, body.encode(), "text/html; charset=utf-8", {"Content-Security-Policy": chrome_csp(nonce)})

    def parse(self) -> tuple[SharedFile | None, str, bool, str | None]:
        """Return (file, sub-path, is_owner, error). error is an http-ish code."""
        parts = urlsplit(self.path)
        segs = [s for s in parts.path.split("/") if s]
        if not segs or len(segs) > 2:
            return None, "", False, "404"
        f = self.store.get(segs[0])
        sub = segs[1] if len(segs) == 2 else ""
        if not f or sub not in ("", "raw", "reply"):
            return None, sub, False, "404"
        key = (parse_qs(parts.query).get("k") or [""])[0]
        owner = bool(key) and hmac.compare_digest(key, f.owner_key)
        if f.access == "private" and not owner:
            return None, sub, False, "404"
        if f.status() != "live":
            return f, sub, owner, "410"
        return f, sub, owner, None

    # -- GET ----------------------------------------------------------------
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/robots.txt":
            return self.send(200, b"User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8")
        if path == "/healthz":
            return self.send(200, f"ok {os.environ.get('SHARELINK_INSTANCE', '')}".strip().encode() + b"\n", "text/plain; charset=utf-8")
        if path == PRIVATE_PREVIEW_ROUTE:
            return self.send(200, PRIVATE_PREVIEW_IMAGE.read_bytes(), "image/jpeg", PREVIEW_IMAGE_HEADERS)
        f, sub, owner, err = self.parse()
        if err == "404" or sub == "reply":
            return self.send_message_page(404, "Nothing here", "This link doesn't exist, or it isn't shared with you.")
        if err == "410":
            reason = "was turned off by the person who shared it" if f.revoked_at else "has expired"
            return self.send_message_page(410, "This link is no longer available", f"The file {reason}.")
        blob = self.store.blob_path(f)
        if not blob.exists():
            return self.send_message_page(410, "This link is no longer available", "The file was deleted.")
        if sub == "raw":
            if not f.is_html:
                return self.send_message_page(404, "Nothing here", "This link doesn't exist.")
            body = blob.read_bytes() + (WIDGET if self.store.answer_items(f.id) else b"")
            return self.send(200, body, f.content_type, {"Content-Security-Policy": artifact_csp(f)})
        ua = self.headers.get("User-Agent", "")
        preview = _PREVIEW_BOTS.search(ua)
        # Chat crawlers need HTML. Keep browser navigation and byte ranges native.
        vary = _preview_vary(f)
        # Some in-app browsers also include the messenger name in their UA.
        # A crawler can request a prefix range, so Range alone isn't a player signal.
        player = f.content_type == "video/mp4" and (
            self.headers.get("Sec-Fetch-Dest") in ("video", "document", "iframe")
            or self.headers.get("Sec-Fetch-Mode") == "navigate"
            or "video/" in self.headers.get("Accept", "").lower()
        )
        if preview and vary and not player:
            body = f'<!doctype html><html><head><meta charset="utf-8">{self.og_tags(f)}</head></html>'
            return self.send(200, body.encode(), "text/html; charset=utf-8",
                             {"Content-Security-Policy": "default-src 'none'", "Vary": vary})
        if not owner and not f.parent_id and not preview:
            self.store.record_open(f.id)
        if f.is_html:
            return self.send_chrome(f, owner)
        return self.send_direct(f, blob)

    def send_direct(self, f: SharedFile, blob) -> None:
        data = blob.read_bytes()
        headers = {
            "Content-Security-Policy": direct_csp(f),
            # Preview cards are embedded by chat apps (WhatsApp Desktop/Web, Slack) from their own origin.
            **(PREVIEW_IMAGE_HEADERS if f.parent_id else {}),
            "Content-Disposition": f"inline; filename=\"{f.slug}{os.path.splitext(f.filename)[1]}\"",
            "Accept-Ranges": "bytes",
        }
        if vary := _preview_vary(f):
            headers["Vary"] = vary
        rng = self.headers.get("Range", "")
        if rng.startswith("bytes=") and "," not in rng:
            start_s, _, end_s = rng[6:].partition("-")
            try:
                if start_s:
                    start = int(start_s)
                    end = int(end_s) if end_s else len(data) - 1
                else:
                    start = max(0, len(data) - int(end_s))
                    end = len(data) - 1
                end = min(end, len(data) - 1)
                if start > end:
                    raise ValueError
            except ValueError:
                return self.send(416, b"", "text/plain", {**headers, "Content-Range": f"bytes */{len(data)}"})
            headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            return self.send(206, data[start : end + 1], f.content_type, headers)
        return self.send(200, data, f.content_type, headers)

    def send_chrome(self, f: SharedFile, owner: bool) -> None:
        nonce = secrets.token_urlsafe(12)
        q = f"?k={f.owner_key}" if owner else ""
        origins = f.external_origins
        services = (
            "None. This page cannot contact any outside service."
            if not origins
            else ", ".join(html.escape(o) for o in origins)
        )
        buttons = "".join(
            f'<button type="button" class="reply" data-option="{i}">{html.escape(b)}</button>'
            for i, b in enumerate(f.buttons)
        )
        footer = (
            f'<footer id="replies"><div class="btns">{buttons}</div><div id="status" role="status" aria-live="polite"></div></footer>'
            if f.buttons
            else ""
        )
        details = [
            ("Made for", html.escape(f.made_for)),
            ("Shared", fmt_date(f.created_at)),
            ("Link expires", fmt_date(f.expires_at)),
            ("Who can open it", "Anyone with the full private link" if f.access == "private" else "Anyone with the link"),
            ("External services", services),
            ("File", f"{html.escape(f.filename)} · {fmt_size(f.size)}"),
        ]
        if owner:
            details.append(("Opens", str(f.opens)))
        rows = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in details)
        body = CHROME_PAGE.format(
            nonce=nonce,
            title=html.escape(f.title),
            made_for=html.escape(f.made_for),
            date=fmt_date(f.created_at),
            rows=rows,
            raw=html.escape(f"{f.path}/raw{q}"),
            reply=json.dumps(f"{f.path}/reply{q}"),
            labels=json.dumps(f.buttons),
            answers=self.answers_json(f),
            footer=footer,
            footer_class="has-footer" if f.buttons else "",
            og=self.og_tags(f),
        )
        self.send(200, body.encode(), "text/html; charset=utf-8", {"Content-Security-Policy": chrome_csp(nonce)})

    def answers_json(self, f: SharedFile) -> str:
        items = self.store.answer_items(f.id)
        saved = {a["item"]: {"answer": a["answer"], "note": a["note"]}
                 for a in self.store.answers(f.id) if a["item"] in items}
        # Reader text goes inside a <script>: no "<" may survive.
        return json.dumps(saved).replace("<", "\\u003c")

    def og_tags(self, f: SharedFile) -> str:
        tags = [("og:type", "website"), ("og:site_name", urlsplit(base_url()).hostname or "")]
        image_url = ""
        prev = self.store.get(f.preview_id) if f.preview_id else None
        if prev and (prev.parent_id != f.id or prev.access != f.access or
                     prev.status() != "live" or not self.store.blob_path(prev).exists()):
            prev = None
        if f.access == "private" and prev and prev.description:
            title, desc = prev.title, prev.description
            image_url, image_type, image_alt = prev.owner_url(), prev.content_type, title
        elif f.access == "private":
            # Chat clients may cache this metadata and fetch the artwork separately.
            title = "Private share"
            desc = "Open the original link to view this file."
            image_url = base_url() + PRIVATE_PREVIEW_ROUTE
            image_type = "image/jpeg"
            image_alt = "A sealed copper envelope with a keyhole"
        else:
            title = f.title
            desc = f.description or f"Made for {f.made_for} · {fmt_date(f.created_at)}"
            tags.append(("og:url", f.url()))
            if prev:
                image_url, image_type, image_alt = prev.url(), prev.content_type, title
        tags += [("og:title", title), ("og:description", desc)]
        if image_url:
            tags += [("og:image", image_url), ("og:image:secure_url", image_url), ("og:image:type", image_type),
                     ("og:image:width", "1200"), ("og:image:height", "630"), ("og:image:alt", image_alt)]
        card = "summary_large_image" if image_url else "summary"
        out = [f'<meta name="description" content="{html.escape(desc)}">',
               f'<meta name="twitter:card" content="{card}">']
        out += [f'<meta property="{k}" content="{html.escape(v)}">' for k, v in tags]
        return "\n".join(out)

    # -- POST ---------------------------------------------------------------
    def do_POST(self) -> None:
        f, sub, owner, err = self.parse()
        if err or sub != "reply" or not f:
            return self.send_json(404 if err != "410" else 410, {"ok": False, "error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        items = self.store.answer_items(f.id)
        if not f.buttons and not items:
            return self.send_json(404, {"ok": False, "error": "not found"})
        if length <= 0 or length > (MAX_ANSWER_BYTES if items else MAX_POST_BYTES):
            return self.send_json(400, {"ok": False, "error": "bad request"})
        try:
            payload = json.loads(self.rfile.read(length))
        except ValueError:
            return self.send_json(400, {"ok": False, "error": "bad request"})
        if isinstance(payload, dict) and "item" in payload:
            return self.post_answer(f, items, payload)
        option = payload.get("option") if isinstance(payload, dict) else None
        label = payload.get("label") if isinstance(payload, dict) else None
        if isinstance(label, str) and option is None:
            matches = [i for i, b in enumerate(f.buttons) if b.lower() == label.strip().lower()]
            option = matches[0] if matches else None
        if not isinstance(option, int) or isinstance(option, bool) or not 0 <= option < len(f.buttons):
            return self.send_json(400, {"ok": False, "error": "unknown option"})
        if not self.limiter.allow(f"ip:{self.client_ip()}", IP_TAP_LIMIT) or not self.limiter.allow(
            f"file:{f.id}", FILE_TAP_LIMIT
        ):
            return self.send_json(429, {"ok": False, "error": "too many taps; try again later"})
        label = f.buttons[option]
        note = clean_note(payload.get("note"))
        first = self.store.record_tap(f.id, option, label, note)
        return self.send_json(200, {"ok": True, "label": label, "first": first})

    def post_answer(self, f: SharedFile, items: set[str], payload: dict) -> None:
        item, answer = payload.get("item"), payload.get("answer")
        note = clean_note(payload.get("note"), MAX_ANSWER_CHARS) if answer == "question" else ""
        if not isinstance(item, str) or item not in items or answer not in ("ok", "question", "clear"):
            return self.send_json(400, {"ok": False, "error": "unknown item"})
        if answer == "question" and not note:
            return self.send_json(400, {"ok": False, "error": "write your question first"})
        if not self.limiter.allow(f"answer-ip:{self.client_ip()}", IP_ANSWER_LIMIT) or not self.limiter.allow(
            f"answer-file:{f.id}", FILE_ANSWER_LIMIT
        ):
            return self.send_json(429, {"ok": False, "error": "too many answers; try again in a few minutes"})
        self.store.record_answer(f.id, item, answer, note)
        return self.send_json(200, {"ok": True, "item": item, "answer": answer, "note": note})


CHROME_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<meta name="referrer" content="no-referrer">
<meta name="color-scheme" content="light dark">
<title>{title}</title>
{og}
<style nonce="{nonce}">
:root {{ --bg:#f6f3ef; --fg:#2b2622; --muted:#7a716a; --line:#e4ddd5; --btn:#2b2622; --btnfg:#fff; --panel:#fffdfb; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#1d1b19; --fg:#ece7e1; --muted:#a39a92; --line:#36312d; --btn:#ece7e1; --btnfg:#1d1b19; --panel:#262320; }} }}
* {{ box-sizing:border-box; }}
html,body {{ margin:0; height:100%; }}
body {{ display:flex; flex-direction:column; height:100vh; height:100dvh; background:var(--bg); color:var(--fg);
  font:14px/1.4 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
header {{ flex:none; display:flex; align-items:center; gap:12px; padding:10px 16px; padding-top:max(10px, env(safe-area-inset-top));
  border-bottom:1px solid var(--line); min-height:48px; position:relative; }}
header h1 {{ flex:1; min-width:0; margin:0; font-size:15px; font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
.meta {{ color:var(--muted); white-space:nowrap; font-size:13px; }}
details {{ flex:none; }}
summary {{ cursor:pointer; list-style:none; font-size:13px; text-decoration:underline; text-underline-offset:3px; white-space:nowrap; }}
summary::-webkit-details-marker {{ display:none; }}
.panel {{ position:absolute; right:12px; top:calc(100% + 6px); z-index:5; width:min(360px, calc(100vw - 24px)); background:var(--panel);
  border:1px solid var(--line); border-radius:12px; padding:14px 16px; box-shadow:0 8px 30px rgba(0,0,0,.18); }}
.panel h2 {{ margin:0 0 8px; font-size:14px; }}
dl {{ margin:0; display:grid; grid-template-columns:auto 1fr; gap:6px 12px; font-size:13px; }}
dt {{ color:var(--muted); }} dd {{ margin:0; overflow-wrap:anywhere; }}
iframe {{ flex:1; width:100%; border:0; display:block; background:#fff; color-scheme:normal; }}
footer {{ flex:none; border-top:1px solid var(--line); padding:10px 16px; padding-bottom:max(10px, env(safe-area-inset-bottom));
  display:flex; flex-wrap:wrap; align-items:center; gap:10px; }}
.btns {{ display:flex; flex-wrap:wrap; gap:8px; }}
button.reply {{ font:inherit; font-weight:600; padding:9px 16px; border-radius:999px; border:0; background:var(--btn); color:var(--btnfg); cursor:pointer; }}
button.reply[disabled] {{ opacity:.55; cursor:default; }}
#status {{ color:var(--muted); font-size:13px; }}
@media (max-width: 560px) {{ .meta .date {{ display:none; }} header {{ gap:8px; padding-left:12px; padding-right:12px; }} }}
</style></head>
<body class="{footer_class}">
<header>
  <h1 title="{title}">{title}</h1>
  <span class="meta">Made for {made_for}<span class="date"> · {date}</span></span>
  <details><summary>Details</summary><div class="panel"><h2>File details</h2><dl>{rows}</dl></div></details>
</header>
<iframe src="{raw}" title="{title}" sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals" referrerpolicy="no-referrer" allow="autoplay; fullscreen; web-share; clipboard-write"></iframe>
{footer}
<script nonce="{nonce}">
(function () {{
  var endpoint = {reply}, labels = {labels}, status = document.getElementById('status');
  var frame = document.querySelector('iframe');
  function send(option, note) {{
    var b = document.querySelector('button.reply[data-option="' + option + '"]');
    if (b && b.disabled) return;
    if (b) b.disabled = true;
    if (status) status.textContent = 'Sending…';
    fetch(endpoint, {{ method: 'POST', headers: {{ 'Content-Type': 'application/json' }}, body: JSON.stringify(note ? {{ option: option, note: String(note).slice(0, 240) }} : {{ option: option }}) }})
      .then(function (r) {{ return r.json().then(function (j) {{ return [r.status, j]; }}); }})
      .then(function (res) {{
        if (res[0] === 200) {{ status.textContent = res[1].first ? 'Sent: "' + res[1].label + '". Thanks!' : 'Already sent: "' + res[1].label + '".'; }}
        else {{ status.textContent = res[1].error || 'Could not send. Try again later.'; if (b) b.disabled = false; }}
        try {{ frame.contentWindow.postMessage({{ type: 'share-reply-result', ok: res[0] === 200, label: labels[option] }}, '*'); }} catch (e) {{}}
      }})
      .catch(function () {{ status.textContent = 'Could not send. Check your connection.'; if (b) b.disabled = false; }});
  }}
  document.querySelectorAll('button.reply').forEach(function (b) {{
    b.addEventListener('click', function () {{ send(parseInt(b.getAttribute('data-option'), 10)); }});
  }});
  // An artifact can trigger a declared button itself: parent.postMessage({{type:'share-reply', label:'Approve', note:'optional short line'}}, '*')
  // Per-item answers: the page posts 'share-answers' to read saved ones, and
  // {{type:'share-answer', item, answer:'ok'|'question'|'clear', note}} to save one.
  var answers = {answers};
  function tell(m) {{ try {{ frame.contentWindow.postMessage(m, '*'); }} catch (e) {{}} }}
  function answer(d) {{
    var item = String(d.item || '');
    fetch(endpoint, {{ method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ item: item, answer: String(d.answer || ''), note: String(d.note || '').slice(0, 500) }}) }})
      .then(function (r) {{ return r.json(); }})
      .then(function (j) {{
        if (j.ok) {{ if (j.answer === 'clear') delete answers[item]; else answers[item] = {{ answer: j.answer, note: j.note }}; }}
        tell({{ type: 'share-answer-result', item: item, ok: !!j.ok, error: j.error || '', answers: answers }});
      }})
      .catch(function () {{ tell({{ type: 'share-answer-result', item: item, ok: false, error: 'Could not send. Check your connection.', answers: answers }}); }});
  }}
  window.addEventListener('message', function (e) {{
    if (e.source !== frame.contentWindow || !e.data) return;
    if (e.data.type === 'share-answers') tell({{ type: 'share-answers-result', answers: answers }});
    if (e.data.type === 'share-answer') answer(e.data);
  }});
  window.addEventListener('message', function (e) {{
    if (e.source !== frame.contentWindow || !e.data || e.data.type !== 'share-reply') return;
    var i = labels.map(function (l) {{ return l.toLowerCase(); }}).indexOf(String(e.data.label || '').toLowerCase());
    if (i >= 0) send(i, e.data.note);
  }});
}})();
</script>
</body></html>
"""

MESSAGE_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><meta name="color-scheme" content="light dark"><title>{heading}</title>
<style nonce="{nonce}">body{{font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;max-width:32rem;margin:18vh auto;padding:0 20px;color:#555}}
h1{{font-size:20px;color:inherit}}@media (prefers-color-scheme: dark){{body{{background:#1d1b19;color:#bbb}}}}</style></head>
<body><h1>{heading}</h1><p>{detail}</p></body></html>
"""


def make_server(store: Store, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"store": store, "limiter": RateLimiter()})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sharelink-admin serve")
    ap.add_argument("--host", default=os.environ.get("SHARELINK_LISTEN", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("SHARELINK_PORT", "8858")))
    args = ap.parse_args(argv)
    addr = ipaddress.ip_address("127.0.0.1" if args.host == "localhost" else args.host)
    if addr.is_unspecified or not addr.is_private:
        ap.error("sharelink listens on a loopback or private address; Caddy or nginx provides HTTPS in front of it")
    store = Store()
    srv = make_server(store, str(addr), args.port)
    srv.RequestHandlerClass.trust_proxy = not addr.is_loopback
    print(f"sharelink serving {store.home} on http://{addr}:{args.port} (public address {base_url()})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
