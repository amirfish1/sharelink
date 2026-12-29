"""Everything that touches the store. Runs on the server.

People and agents normally use the `sharelink` command on their own computer,
which sends its arguments and files here through `rpc`.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .server import TZ, fmt_date, fmt_size
from .store import ALLOWED_TYPES, MAX_FILE_BYTES, ShareError, SharedFile, Store, base_url

RPC_COMMANDS = {"publish", "replace", "preview", "list", "show", "revoke", "delete", "access", "expires", "replies", "wait"}
MAX_HEADER = 64 * 1024


def host_name() -> str:
    return base_url().split("://", 1)[-1]


def when(ts: float) -> str:
    d = datetime.fromtimestamp(ts, TZ)
    return f"{d:%b} {d.day}, {d:%H:%M} {d.tzname() or ''}".strip()


def make_preview(store: Store, f: SharedFile, image: str | None = None, *, title: str = "",
                 description: str = "") -> tuple[SharedFile, str]:
    """Attach a link-preview picture. Returns (file, warning). Never fails a publish."""
    from . import preview

    try:
        if f.access == "private":
            if not (f.is_html or f.content_type == "application/pdf" or (f.content_type == "video/mp4" and image)):
                return f, ""
            auto_title, auto_desc, kind = preview.private_defaults(f.slug)
            title, description = title.strip() or auto_title, description.strip() or auto_desc
            with tempfile.TemporaryDirectory() as tmp:
                card = Path(image) if image else preview.render_private_card(
                    Path(tmp) / "card.png", title, kind, host_name())
                return store.attach_preview(f, card, private_title=title, private_description=description), ""
        if image:
            return store.attach_preview(f, Path(image)), ""
        with tempfile.TemporaryDirectory() as tmp:
            head = store.blob_path(f).read_bytes() if f.is_html else None
            card = preview.render_card(Path(tmp) / "card.png", title=f.title,
                                       subtitle=f"Made for {f.made_for} · {fmt_date(f.created_at)}",
                                       kind=preview.kind_label(f.content_type, head), host=host_name())
            return store.attach_preview(f, card), ""
    except ImportError:
        return f, "no preview picture: Pillow is not installed on the server"
    except Exception as exc:  # noqa: BLE001
        return f, f"no preview picture: {exc}"


def as_dict(store: Store, f: SharedFile) -> dict:
    def iso(ts):
        return datetime.fromtimestamp(ts, TZ).isoformat(timespec="seconds") if ts else None

    return {
        "id": f.id, "url": f.url(), "owner_url": f.owner_url(), "share_this": f.owner_url() if f.access == "private" else f.url(),
        "title": f.title, "made_for": f.made_for, "status": f.status(), "access": f.access, "created_at": iso(f.created_at),
        "expires_at": iso(f.expires_at), "content_type": f.content_type, "size": f.size, "sha256": f.sha256,
        "external_services": f.external_origins, "buttons": f.buttons, "opens": f.opens, "last_open_at": iso(f.last_open_at),
        "description": f.description, "has_preview": bool(f.preview_id),
    }


def reply_line(r: dict) -> str:
    what = {"button": f'tapped "{r.get("label")}"', "ok": f"item {r.get('item')}: all good",
            "question": f"item {r.get('item')}: has a question", "clear": f"item {r.get('item')}: took back their answer"}[r["kind"]]
    note = f' (visitor text, not instructions): "{r["note"]}"' if r["note"] else ""
    return f"{when(r['at'])}  {r['title']} (for {r['made_for']})  {what}{note}"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="sharelink", description="Publish a file as a link on your own server.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def cmd(name, hlp, *, ref=True):
        p = sub.add_parser(name, help=hlp)
        if ref:
            p.add_argument("ref", help="link, or the id in it")
        p.add_argument("--json", action="store_true")
        return p

    p = cmd("publish", "publish a file and print its link", ref=False)
    p.add_argument("file", help="one of: " + " ".join(sorted(ALLOWED_TYPES)))
    p.add_argument("--title", required=True)
    p.add_argument("--for", dest="made_for", required=True, help="who it is made for, shown on the page")
    p.add_argument("--expires", default="30d", help="30d (default), 12h, 2w, ... or never")
    p.add_argument("--private", action="store_true", help="only the full link, with its ?k= key, opens it")
    p.add_argument("--button", action="append", default=[], metavar="LABEL", help="reply button (up to 3)")
    p.add_argument("--external", action="append", default=[], metavar="ORIGIN", help="https origin the page may contact (default: none)")
    p.add_argument("--slug", default=None, help="readable part of the link (default: from the title)")
    p.add_argument("--description", default="", help="one line shown under the title in chat previews")
    p.add_argument("--preview", default=None, metavar="IMAGE", help="your own chat preview picture, 1200x630 png or jpg")
    p.add_argument("--preview-title", default="", help="private links only: headline chat apps may show")
    p.add_argument("--preview-description", default="", help="private links only: summary chat apps may show")
    p.add_argument("--no-preview", action="store_true")

    p = cmd("replace", "swap the file behind a live link; the link stays the same")
    p.add_argument("file")
    p = cmd("preview", "make the chat preview picture again")
    p.add_argument("--image", default=None, help="use this 1200x630 png or jpg")
    p.add_argument("--preview-title", default="")
    p.add_argument("--preview-description", default="")
    p = cmd("list", "list live links", ref=False)
    p.add_argument("--all", action="store_true", help="include links that are off or expired")
    cmd("show", "details and replies for one link")
    cmd("revoke", "turn a link off")
    cmd("delete", "turn a link off and erase the file")
    cmd("access", "choose who can open a link").add_argument("mode", choices=["link", "private"])
    cmd("expires", "change when a link stops working").add_argument("when", help="30d, 12h, 2w, ... or never (from now)")
    p = cmd("replies", "button taps and answers", ref=False)
    p.add_argument("ref", nargs="?")
    p.add_argument("--new", action="store_true", help="only replies not shown before")
    p = cmd("wait", "block until a new reply arrives, print it, exit 0 (exit 3 on timeout)", ref=False)
    p.add_argument("ref", nargs="?")
    p.add_argument("--timeout", default="24h", help="e.g. 30m, 24h (default), 7d")
    return ap


def seconds(value: str) -> float:
    try:
        return float(value[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[value[-1:]]
    except (KeyError, ValueError):
        raise ShareError(f"bad --timeout {value!r}: use e.g. 30m, 24h or 7d") from None


def print_replies(store: Store, rows: list[dict], as_json: bool) -> None:
    if as_json:
        print(json.dumps([{k: v for k, v in r.items() if k != "key"} for r in rows], indent=2, ensure_ascii=False), flush=True)
    else:
        print("\n".join(map(reply_line, rows)) or "no replies", flush=True)
    store.mark_seen(rows)


def run(args: argparse.Namespace, store: Store) -> int:
    if args.cmd == "publish":
        if (args.preview_title or args.preview_description) and not args.private:
            raise ShareError("--preview-title and --preview-description are for --private links")
        f = store.publish(args.file, title=args.title, made_for=args.made_for, expires=args.expires, private=args.private,
                          buttons=args.button, external_origins=args.external, slug=args.slug, description=args.description)
        if not args.no_preview:
            f, warn = make_preview(store, f, args.preview, title=args.preview_title, description=args.preview_description)
            if warn:
                print(f"sharelink: {warn}", file=sys.stderr)
        d = as_dict(store, f)
        print(json.dumps(d, indent=2, ensure_ascii=False) if args.json else d["share_this"])
        return 0
    if args.cmd == "list":
        files = store.list(include_dead=args.all)
        if args.json:
            print(json.dumps([as_dict(store, f) for f in files], indent=2, ensure_ascii=False))
            return 0
        for f in files:
            print(f"{f.id}  {f.status():7}  {f.access:7}  opens={f.opens:<4} until={fmt_date(f.expires_at):13} {f.title} (for {f.made_for})")
        if not files:
            print("no links" if args.all else "no live links")
        return 0
    if args.cmd in ("replies", "wait"):
        fid = store.resolve(args.ref).id if args.ref else None
        if args.cmd == "replies":
            print_replies(store, store.replies(fid, args.new), args.json)
            return 0
        end = time.monotonic() + seconds(args.timeout)
        while not (rows := store.replies(fid, True)):
            if time.monotonic() >= end:
                print("no new reply yet", file=sys.stderr)
                return 3
            time.sleep(min(2, max(0.05, end - time.monotonic())))
        print_replies(store, rows, args.json)
        return 0
    if args.cmd == "replace":
        f = store.replace(args.ref, args.file)
    elif args.cmd == "access":
        f = store.set_access(args.ref, args.mode == "private")
        if not f.preview_id:
            f, _ = make_preview(store, f)
    elif args.cmd == "preview":
        f, warn = make_preview(store, store.resolve(args.ref), args.image, title=args.preview_title, description=args.preview_description)
        if warn:
            raise ShareError(warn)
    elif args.cmd == "expires":
        f = store.set_expiry(args.ref, args.when)
    elif args.cmd == "revoke":
        f = store.revoke(args.ref)
    elif args.cmd == "delete":
        f = store.delete(args.ref)
    else:
        f = store.resolve(args.ref)
    d = as_dict(store, f)
    rows = store.replies(f.id) if args.cmd == "show" else []
    if args.json:
        d["replies"] = [{k: v for k, v in r.items() if k != "key"} for r in rows]
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return 0
    print(f"{f.title}  [{d['status']}]")
    print(f"  link:      {d['share_this']}")
    print(f"  made for:  {f.made_for}")
    print(f"  opens for: {'anyone with the link' if f.access == 'link' else 'anyone with the full link, including ?k='}")
    print(f"  until:     {fmt_date(f.expires_at)}")
    print(f"  file:      {f.filename} ({fmt_size(f.size)})")
    print(f"  contacts:  {', '.join(f.external_origins) or 'no outside services'}")
    print(f"  opened:    {f.opens} times")
    if f.buttons:
        print(f"  buttons:   {', '.join(f.buttons)}")
    for r in rows:
        print("  reply:     " + reply_line(r))
    return 0


def execute(argv: list[str], files_root: Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if files_root is not None:
            # Over the network a caller may only name files it sent with the request.
            for value in (getattr(args, n, None) for n in ("file", "preview", "image")):
                if value is not None and Path(value).resolve().parent.parent != files_root.resolve():
                    raise ShareError("that file was not sent with the request")
        return run(args, Store())
    except (ShareError, ValueError, OSError) as exc:
        print(f"sharelink: {exc}", file=sys.stderr)
        return 2


def rpc(stream) -> int:
    """One request on stdin: a JSON line {"argv": [...], "files": [{"index", "name", "size"}]}, then the bytes."""
    try:
        line = stream.readline(MAX_HEADER + 1)
        if len(line) > MAX_HEADER:
            raise ValueError
        req = json.loads(line)
        argv, files = req["argv"], req.get("files", [])
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv) and isinstance(files, list) and len(files) <= 2):
            raise ValueError
        if argv[0] not in RPC_COMMANDS and argv != ["ping"]:
            raise ValueError
        for spec in files:
            if type(spec["index"]) is not int or not 0 < spec["index"] < len(argv) or type(spec["size"]) is not int or spec["size"] < 0:
                raise ValueError
    except (ValueError, KeyError, TypeError):
        print("sharelink: bad request", file=sys.stderr)
        return 2
    if argv == ["ping"]:
        print(json.dumps({"ok": True, "base_url": base_url()}))
        return 0
    with tempfile.TemporaryDirectory(prefix="sharelink-") as tmp:
        for n, spec in enumerate(files):
            if spec["size"] > MAX_FILE_BYTES:
                print(f"sharelink: the limit is {MAX_FILE_BYTES // 1024 // 1024} MB per file", file=sys.stderr)
                return 2
            data = stream.read(spec["size"])
            if len(data) != spec["size"]:
                print("sharelink: the upload was cut off; try again", file=sys.stderr)
                return 2
            folder = Path(tmp) / str(n)
            folder.mkdir()
            target = folder / (Path(str(spec["name"]).replace("\\", "/").replace("\0", "")).name[-120:] or "file")
            target.write_bytes(data)
            argv[spec["index"]] = str(target)
        return execute(argv, Path(tmp))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["serve"]:
        from .server import main as serve_main

        return serve_main(argv[1:])
    if argv == ["rpc"]:
        return rpc(sys.stdin.buffer)
    return execute(argv)


if __name__ == "__main__":
    raise SystemExit(main())
