"""`sharelink local`: use sharelink on this computer only, with no server.

A small background process on 127.0.0.1 shows the pages. Any sharelink command
starts it again when it is not running, for example after a restart.
"""
from __future__ import annotations

import argparse
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from .client import config_dir, load_config, save_config

ROOT = Path(__file__).resolve().parent.parent
FIRST_PORT = 8858


def is_local(cfg: dict | None) -> bool:
    return bool(cfg) and cfg.get("via") == "this-computer"


def environment(cfg: dict) -> dict[str, str]:
    from .setup import timezone_name

    return {**os.environ, "PYTHONPATH": str(ROOT), "SHARELINK_BASE_URL": cfg["base_url"], "SHARELINK_PORT": str(cfg["port"]),
            "SHARELINK_LISTEN": "127.0.0.1", "SHARELINK_INSTANCE": cfg["instance"], "SHARELINK_TZ": timezone_name()}


def running(cfg: dict) -> bool:
    """True only for our own process, not for something else on the same port."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(cfg["base_url"] + "/healthz", timeout=3) as r:
            return r.read(200).decode(errors="replace").split() == ["ok", cfg["instance"]]
    except (OSError, ValueError):
        return False


def port_is_free(port: int) -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def start(cfg: dict) -> None:
    if running(cfg):
        return
    log = config_dir() / "local.log"
    with open(log, "wb") as out:
        p = subprocess.Popen([sys.executable, "-B", "-m", "sharelink.admin", "serve"], env=environment(cfg), cwd=str(config_dir()),
                             stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    exited = 0
    for _ in range(100):
        if running(cfg):
            if p.poll() is None:  # else another command started it first
                (config_dir() / "local.pid").write_text(str(p.pid))
            return
        if p.poll() is not None:  # it gave up; allow a moment for a copy started by another command
            exited += 1
            if exited > 10:
                break
        time.sleep(0.1)
    if p.poll() is None:
        p.terminate()
    raise SystemExit(f"sharelink: could not start on {cfg['base_url']}. Details: {log}\n"
                     "If an agent ran this inside a sandbox (Codex does), allow this command to run outside it. Otherwise another program may be using the port.")


def first_start() -> dict:
    """Use the first port that works, and only then save the choice."""
    config_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    failure = SystemExit(f"sharelink: ports {FIRST_PORT} to {FIRST_PORT + 19} are all in use.")
    for port in [p for p in range(FIRST_PORT, FIRST_PORT + 20) if port_is_free(p)][:6]:
        cfg = {"host": "this computer", "via": "this-computer", "base_url": f"http://127.0.0.1:{port}", "port": port,
               "instance": secrets.token_hex(8), "transport": [sys.executable, "-B", "-m", "sharelink.admin", "rpc"]}
        try:
            start(cfg)
        except SystemExit as exc:  # often another program took the port just now
            failure = exc
            continue
        save_config(cfg)
        return cfg
    raise failure


def stop(cfg: dict) -> int:
    pid = config_dir() / "local.pid"
    if not running(cfg) or not pid.exists():
        print("sharelink is not running on this computer.")
        return 0
    os.kill(int(pid.read_text()), signal.SIGTERM)
    pid.unlink()
    print("Stopped. Links open again after the next sharelink command.")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="sharelink local", description="Use sharelink on this computer only. Links open here and nowhere else.")
    ap.add_argument("action", nargs="?", choices=["start", "stop"], default="start")
    ap.add_argument("--switch", action="store_true", help="publish here from now on, instead of to your server")
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.action == "stop":
        if not is_local(cfg):
            print("sharelink is not set up for this computer only.")
            return 1
        return stop(cfg)
    if cfg and not is_local(cfg) and not a.switch:
        print(f"This computer already publishes to {cfg.get('base_url', 'your server')}. To publish here instead, run: sharelink local --switch\n"
              f"To go back afterwards: sharelink setup connect {cfg.get('host', 'HOST')}")
        return 1
    if is_local(cfg):
        start(cfg)
    else:
        cfg = first_start()
    print(f"Ready at {cfg['base_url']}. Links open on this computer only.\n"
          "Try: sharelink publish page.html --title \"My page\" --for \"me\"\n"
          "To send links to other people or open them on a phone, set up a server later: SETUP.md")
    return 0
