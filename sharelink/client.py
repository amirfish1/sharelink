"""The `sharelink` command on your own computer.

Publishing commands are sent to your server over SSH. `sharelink setup ...`
prepares that server; see SETUP.md. `sharelink local` needs no server.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .admin import build_parser
from .store import MAX_FILE_BYTES, find_secrets

FILE_ARGS = ("file", "preview", "image")


def config_dir() -> Path:
    return Path(os.environ.get("SHARELINK_CONFIG_DIR") or "~/.config/sharelink").expanduser()


def load_config() -> dict | None:
    try:
        return json.loads((config_dir() / "config.json").read_text())
    except FileNotFoundError:
        return None


def save_config(cfg: dict) -> None:
    config_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    path = config_dir() / "config.json"
    path.write_text(json.dumps(cfg, indent=2) + "\n")
    path.chmod(0o600)


class _Arg(str):
    """A distinct object per argument, so a parsed value can be traced back to its position."""


def pack(argv: list[str]) -> bytes:
    """Build one rpc request, replacing each local file argument with its bytes."""
    argv = [_Arg(a) for a in argv]
    args = build_parser().parse_args(argv)
    files, blobs = [], []
    for name in FILE_ARGS:
        value = getattr(args, name, None)
        if value is None:
            continue
        path = Path(value).expanduser()
        if not path.is_file():
            raise SystemExit(f"sharelink: no such file: {value}")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise SystemExit(f"sharelink: {path.name} is over the {MAX_FILE_BYTES // 1024 // 1024} MB limit")
        data = path.read_bytes()
        # Checked here first, so a file with a password in it never leaves this computer.
        if leaks := find_secrets(data):
            raise SystemExit(f"sharelink: not sent. {path.name} looks like it contains: {', '.join(leaks)}")
        index = next((i for i, a in enumerate(argv) if a is value), None)
        if index is None:
            raise SystemExit(f"sharelink: use a space instead of '=' before {value}")
        files.append({"index": index, "name": path.name, "size": len(data)})
        blobs.append(data)
    return json.dumps({"argv": argv, "files": files}).encode() + b"\n" + b"".join(blobs)


def call(cfg: dict, argv: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cfg["transport"], input=pack(argv) if argv != ["ping"] else b'{"argv":["ping"]}\n', **kw)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["setup"]:
        from .setup import main as setup_main

        return setup_main(argv[1:])
    from . import local

    if argv[:1] == ["local"]:
        return local.main(argv[1:])
    if not argv or argv[0] in ("-h", "--help"):
        build_parser().print_help()
        print("\n  local               use sharelink on this computer only, with no server"
              "\n  setup               prepare or check your server (sharelink setup --help)")
        return 0
    build_parser().parse_args(argv)  # wrong usage and --help never need the server
    cfg = load_config()
    if cfg is None:
        print("sharelink: not set up yet. For links that open on this computer only: sharelink local\n"
              "For links anyone can open, use your own server. Follow SETUP.md, starting with: sharelink setup probe HOST", file=sys.stderr)
        return 2
    extra = {}
    if local.is_local(cfg):
        local.start(cfg)
        extra["env"] = local.environment(cfg)
        if argv[0] == "publish" and "--no-preview" not in argv:
            argv = [*argv, "--no-preview"]  # chat apps cannot reach this computer
    try:
        while True:
            rc = call(cfg, argv, **extra).returncode
            if rc == 255 and argv[0] == "wait":  # the computer slept or changed networks
                time.sleep(15)
                continue
            if rc == 255:
                print("sharelink: could not reach the server. Check with: sharelink setup verify", file=sys.stderr)
            return rc
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
