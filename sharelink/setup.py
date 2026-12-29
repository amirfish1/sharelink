"""`sharelink setup`: prepare your server from your own computer.

Every step prints what it found and a NEXT line, so a person or an agent can
follow along. `probe`, `dns` and `verify` change nothing on the server.
HOST is whatever you type after `ssh`, or `local` on the server itself.
"""
from __future__ import annotations

import argparse
import getpass
import io
import ipaddress
import json
import os
import re
import shlex
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .client import call, config_dir, load_config, save_config

ROOT = Path(__file__).resolve().parent.parent
REMOTE_DIR = ".sharelink-install"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3"]
DNS_HOSTS = {"cloudflare": "Cloudflare", "domaincontrol": "GoDaddy", "registrar-servers": "Namecheap", "awsdns": "AWS Route 53",
             "googledomains": "Google Cloud DNS or Squarespace", "squarespace": "Squarespace", "digitalocean": "DigitalOcean",
             "hetzner": "Hetzner", "vercel-dns": "Vercel", "nsone": "NS1 or Netlify", "porkbun": "Porkbun", "gandi": "Gandi",
             "ovh": "OVH", "wixdns": "Wix", "name-services": "Enom", "ui-dns": "IONOS", "dns-parking": "Hostinger"}
CLOUD_FIREWALLS = {"Amazon": "AWS: EC2 > Security Groups > Inbound rules", "Google": "Google Cloud: VPC network > Firewall",
                   "Microsoft": "Azure: the VM > Networking > Inbound port rules",
                   "Oracle": "Oracle Cloud: the subnet's Security List (its Linux images also block ports with iptables)",
                   "Hetzner": "Hetzner Cloud: Firewalls (only if you created one)", "DigitalOcean": "DigitalOcean: Networking > Firewalls (only if you created one)"}


def shell(host: str) -> list[str]:
    return ["sh", "-c"] if host == "local" else [*SSH, host]


def on_host(host: str, command: str, data: bytes | None = None, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([*shell(host), command], input=data, **kw)


# -- looking at the server ---------------------------------------------------

def probe(host: str) -> dict:
    p = on_host(host, "sh -s", (ROOT / "server/probe.sh").read_bytes(), capture_output=True)
    if p.returncode or b"kernel=" not in p.stdout:
        err = p.stderr.decode(errors="replace").strip()
        hint = ""
        if "Host key verification failed" in err:
            hint = "\nNEXT: run `ssh " + host + "` yourself once, check the fingerprint, answer yes, then try again."
        elif "Permission denied" in err:
            hint = "\nNEXT: this computer needs an SSH key on that server. Password-only logins do not work here; see 'SSH' in SETUP.md."
        raise SystemExit(f"Could not log in to {host}.\n{err}{hint}")
    info: dict = {"services": []}
    for line in p.stdout.decode(errors="replace").splitlines():
        k, _, v = line.partition("=")
        if k == "service":
            info["services"].append(v)
        else:
            info[k] = v.strip()
    info["plan"], info["blockers"] = plan(info)
    return info


def plan(i: dict) -> tuple[str, list[str]]:
    """Choose a web server route, and list what must be solved first."""
    stop = []
    if i.get("kernel") != "Linux" or i.get("systemd") != "yes":
        stop.append("The server must be Linux with systemd (a normal VPS). Containers, shared web hosting, Macs and Windows are not supported.")
    if i.get("sudo") == "no":
        stop.append("This login cannot use sudo. Use root, or a login that can.")
    if i.get("python") and tuple(map(int, i["python"].split("."))) < (3, 9):
        stop.append(f"Python {i['python']} is too old; 3.9 or newer is needed.")
    if not i.get("python") and i.get("packages") not in ("apt-get", "dnf"):
        stop.append("Install Python 3.9 or newer first.")
    used = f"{i.get('port80', '')} {i.get('port443', '')}".strip()
    if "caddy" in i["services"]:
        return "caddy", stop
    if "nginx" in i["services"]:
        return "nginx", stop
    if used or i.get("docker_web"):
        return "manual", stop
    if i.get("packages") not in ("apt-get", "dnf"):
        stop.append("Install Caddy first (https://caddyserver.com/docs/install).")
    return "new-caddy", stop


PLANS = {
    "caddy": "Caddy already runs here. Setup adds one site to it; your other sites stay as they are.",
    "nginx": "nginx already runs here. Setup adds one site and gets a free certificate with certbot; your other sites stay as they are.",
    "new-caddy": "Nothing uses the web ports. Setup installs Caddy, which provides HTTPS.",
    "manual": "Another program uses the web ports. Setup installs sharelink and leaves that program alone; the agent then adds one route to it (see 'Another web server' in SETUP.md).",
}


def cmd_probe(a) -> int:
    i = probe(a.host)
    if a.json:
        print(json.dumps(i, indent=2))
        return 1 if i["blockers"] else 0
    print(f"Server:      {i.get('os')} ({i.get('provider') or 'unknown provider'}), {i.get('disk_free')} free")
    print(f"Login:       {i.get('user')}, " + {"root": "is root", "yes": "can use sudo", "password": "sudo may ask for a password", "no": "no sudo"}[i.get("sudo", "no")])
    print(f"Python:      {i.get('python') or 'missing, setup installs it'}")
    print(f"Public IP:   {i.get('public_ip') or 'unknown'}")
    print(f"Port 80/443: {i.get('port80') or 'free'} / {i.get('port443') or 'free'}" + (f"  Docker: {i['docker_web']}" if i.get("docker_web") else ""))
    print(f"Firewall:    {i.get('firewall')}")
    if i.get("installed"):
        print(f"Installed:   {i['installed']} (running setup again updates it)")
    print(f"Plan:        {PLANS[i['plan']]}")
    if i.get("firewall") == "iptables":
        print("Note:        this server has its own iptables rules, which setup does not change. Ports 80 and 443 may need opening.")
    for b in i["blockers"]:
        print(f"BLOCKER:     {b}")
    if i["blockers"]:
        return 1
    print(f"NEXT: choose the address for links, then run: sharelink setup dns {a.host} --domain files.example.com")
    if i.get("public_ip"):
        print(f"      No domain? Try it now with: {i['public_ip'].replace('.', '-')}.sslip.io")
    return 0


# -- domain ------------------------------------------------------------------

def lookup(domain: str) -> list[str]:
    try:
        return sorted({r[4][0] for r in socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)})
    except (socket.gaierror, UnicodeError):
        return []


def dns_host(domain: str) -> tuple[str, str]:
    """(zone, who runs its DNS), from a public resolver. Empty strings when unknown."""
    labels = domain.split(".")
    for n in range(len(labels) - 1):
        zone = ".".join(labels[n:])
        try:
            with urllib.request.urlopen(f"https://dns.google/resolve?name={zone}&type=NS", timeout=8) as r:
                names = [x["data"].lower() for x in json.load(r).get("Answer", []) if x.get("type") == 2]
        except (OSError, ValueError):
            return "", ""
        if names:
            return zone, next((v for k, v in DNS_HOSTS.items() if k in names[0]), names[0].rstrip("."))
    return "", ""


def is_cloudflare(ip: str) -> bool:
    nets = ("104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "162.158.0.0/15", "188.114.96.0/20", "2606:4700::/32", "2a06:98c0::/29")
    return any(ipaddress.ip_address(ip) in ipaddress.ip_network(n) for n in nets if (":" in ip) == (":" in n))


def cmd_dns(a) -> int:
    ip = a.ip or probe(a.host).get("public_ip")
    if not ip:
        print("Could not find the server's public IP. Pass it with --ip.")
        return 1
    found = lookup(a.domain)
    if ip in found:
        extra = [x for x in found if x != ip and ":" in x]
        print(f"OK: {a.domain} points to {ip}.")
        if extra:
            print(f"Note: it also has an IPv6 address ({extra[0]}). If that is not this server, remove the AAAA record.")
        print(f"NEXT: sharelink setup install {a.host} --domain {a.domain}")
        return 0
    if found and is_cloudflare(found[0]):
        print(f"{a.domain} goes through Cloudflare's proxy.\nNEXT: in Cloudflare > DNS, set this record to 'DNS only' (grey cloud), pointing to {ip}. Then run this again.")
        return 1
    zone, provider = dns_host(a.domain)
    print(f"{a.domain} " + (f"points to {', '.join(found)}, not to this server ({ip})." if found else "does not exist yet, or has not spread yet."))
    print("NEXT: add this DNS record" + (f" at {provider}, which runs DNS for {zone}" if provider else " where the domain is managed") + ":")
    name = a.domain[: -len(zone) - 1] if zone and a.domain != zone else ("@" if zone else a.domain)
    print(f"        Type: A    Name: {name}    Value: {ip}    TTL: automatic")
    if provider == "Cloudflare":
        print("        Proxy status: DNS only (grey cloud)")
    print("      It usually works within minutes. Then run this command again.")
    return 1


# -- installing ----------------------------------------------------------------

def bundle() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name in ("sharelink", "server"):
            t.add(ROOT / name, name, filter=lambda x: None if "__pycache__" in x.name else x)
    return buf.getvalue()


def make_key() -> Path:
    key = config_dir() / "id_ed25519"
    if not key.exists():
        config_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "sharelink", "-f", str(key)], check=True)
    return key


def timezone_name() -> str:
    if re.fullmatch(r"[A-Za-z]+/[A-Za-z0-9_+/-]+", os.environ.get("TZ", "")):
        return os.environ["TZ"]
    parts = os.path.realpath("/etc/localtime").split("zoneinfo/")
    return parts[1] if len(parts) == 2 else ""


def upload(host: str, extra: dict[str, bytes]) -> None:
    p = on_host(host, f"rm -rf ~/{REMOTE_DIR} && mkdir -m 700 ~/{REMOTE_DIR} && tar -xzf - -C ~/{REMOTE_DIR}", bundle())
    if p.returncode:
        raise SystemExit("Could not copy the installer to the server.")
    for name, data in extra.items():
        on_host(host, f"cat > ~/{REMOTE_DIR}/{name}", data, check=True)


def run_installer(host: str, info: dict, args: list[str]) -> int:
    """Run the server installer. Returns 4 when a person must type the sudo password."""
    command = f"sh ~/{REMOTE_DIR}/server/install.sh {shlex.join(args)}"
    if info["sudo"] == "root":
        return on_host(host, command).returncode
    if info["sudo"] == "yes":
        return on_host(host, "sudo -n " + command).returncode
    full = "sudo " + command
    print("This login's sudo asks for a password, which must not go through an agent or chat.")
    print("NEXT: run this yourself in a terminal, and type the password there:")
    print("  " + (full if host == "local" else f"ssh -t {shlex.quote(host)} {shlex.quote(full)}"))
    return 4


def transports(host: str, user: str) -> list[tuple[str, list[str]]]:
    """Ways to publish, preferred first: a key that can only publish, then the normal login."""
    via_login = "sudo -n -u sharelink /usr/local/bin/sharelink-admin rpc"
    if host == "local":
        return [("sudo", via_login.split())]
    key = str(config_dir() / "id_ed25519")
    return [("key", [*SSH, "-i", key, "-o", "IdentitiesOnly=yes", "-l", "sharelink", host, "rpc"]),
            ("sudo", [*SSH, host, via_login])]


def connect(host: str, user: str) -> str | None:
    for name, transport in transports(host, user):
        try:
            p = call({"transport": transport}, ["ping"], capture_output=True, timeout=40)
            base = json.loads(p.stdout)["base_url"] if p.returncode == 0 else None
        except (ValueError, KeyError, subprocess.TimeoutExpired):
            base = None
        if base:
            save_config({"host": host, "base_url": base, "via": name, "transport": transport})
            return base
    return None


def cmd_install(a) -> int:
    info = probe(a.host)
    if info["blockers"]:
        print("\n".join("BLOCKER: " + b for b in info["blockers"]))
        return 1
    print(f"Plan: {PLANS[info['plan']] if a.proxy == 'auto' else 'web server chosen by you: ' + a.proxy}")
    proxy = a.proxy if a.proxy != "auto" else {"caddy": "caddy", "nginx": "nginx", "new-caddy": "caddy", "manual": "none"}[info["plan"]]
    args, extra = ["--domain", a.domain.lower(), "--proxy", proxy, "--tz", timezone_name()], {}
    if a.email:
        args += ["--email", a.email]
    if a.listen:
        args += ["--listen", a.listen]
    if a.internal_tls:
        args.append("--internal-tls")
    if a.host == "local":
        args += ["--grant-user", getpass.getuser()]
    else:
        extra["key.pub"] = make_key().with_suffix(".pub").read_bytes()
        args += ["--pubkey", "PUBKEY"]
    upload(a.host, extra)
    if extra:
        home = on_host(a.host, 'printf %s "$HOME"', capture_output=True).stdout.decode()
        args[args.index("PUBKEY")] = f"{home}/{REMOTE_DIR}/key.pub"
    rc = run_installer(a.host, info, args)
    if rc == 4:
        print(f"Then run: sharelink setup connect {a.host}")
        return 4
    if rc:
        return rc
    return finish(a.host, info, proxy)


def finish(host: str, info: dict, proxy: str = "") -> int:
    base = connect(host, info["user"])
    if not base and host != "local":
        print("The server's SSH settings do not allow the publish-only key. Using your normal login instead.")
        rc = run_installer(host, info, ["--proxy", "none", "--grant-user", info["user"]])
        if rc:
            if rc == 4:
                print(f"Then run: sharelink setup connect {host}")
            return rc
        base = connect(host, info["user"])
    if not base:
        print("BLOCKER: installed, but this computer cannot publish to it yet. Run: sharelink setup connect " + host)
        return 1
    on_host(host, f"rm -rf ~/{REMOTE_DIR}")
    print(f"This computer can now publish to {base}.")
    if proxy == "none":
        print("NEXT: add a route from your web server to sharelink ('Another web server' in SETUP.md), then run: sharelink setup verify")
    else:
        print("NEXT: sharelink setup verify")
    return 0


def cmd_connect(a) -> int:
    return finish(a.host, probe(a.host))


# -- checking --------------------------------------------------------------------

TEST_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>It works</title><style>body{font:18px/1.5 system-ui,sans-serif;max-width:32rem;margin:18vh auto;padding:0 24px;color:#2b2622}
h1{font-size:2rem;margin:0 0 .5rem}</style><h1>Your links work</h1>
<p>This page came from your own server. Ask your agent to make something and send you a link.</p>
<p>Tap the button below to check that replies reach your agent.</p>"""


def fetch(url: str, ctx, ua: str = "Mozilla/5.0 sharelink-verify") -> tuple[int, str]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": ua}), timeout=15, context=ctx) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, ""


def why_unreachable(domain: str, exc: Exception, info: dict) -> str:
    ip, found = info.get("public_ip", ""), lookup(domain)
    if not found:
        return f"{domain} does not exist yet. Run: sharelink setup dns HOST --domain {domain}"
    if ip and ip not in found:
        return f"{domain} points to {', '.join(found)}, but the server is {ip}. Run: sharelink setup dns HOST --domain {domain}"
    reason = getattr(exc, "reason", exc)
    for port in (80, 443):
        try:
            socket.create_connection((domain, port), 8).close()
        except OSError:
            panel = next((v for k, v in CLOUD_FIREWALLS.items() if k.lower() in info.get("provider", "").lower()), "your hosting provider's firewall page")
            return f"Port {port} is not reachable from here. Open TCP ports 80 and 443 for everyone. Check: {panel}. Server firewall: {info.get('firewall')}."
    if isinstance(reason, ssl.SSLError):
        return "The ports are open but there is no valid certificate yet. Wait a minute and try again. Still failing? On the server: journalctl -u caddy -n 30 (or run install again for nginx)."
    return f"The connection failed: {reason}"


def cmd_verify(a) -> int:
    cfg = load_config()
    if not cfg:
        print("Nothing is set up yet. Start with: sharelink setup probe HOST")
        return 1
    if cfg.get("via") == "this-computer":
        print("sharelink is set up for this computer only, so there is no server to check. To check it: sharelink local")
        return 1
    p = call(cfg, ["ping"], capture_output=True)
    if p.returncode:
        print(f"BLOCKER: cannot publish to {cfg['host']}: {p.stderr.decode(errors='replace').strip()}\nNEXT: sharelink setup connect {cfg['host']}")
        return 1
    print("OK: this computer can publish")
    base = json.loads(p.stdout)["base_url"]
    ctx = ssl._create_unverified_context() if a.insecure else ssl.create_default_context()
    domain, error = base.split("://", 1)[1], None
    for _ in range(1 if a.no_wait else 12):  # a new certificate can take a minute
        try:
            status, body = fetch(base + "/robots.txt", ctx)
            error = None if status == 200 and "Disallow" in body else f"{base} answers, but not from sharelink (status {status}). Check the route in your web server."
            break
        except OSError as exc:
            error = exc
            if not lookup(domain):
                break
            time.sleep(0 if a.no_wait else 5)
    if error:
        print("BLOCKER: " + (error if isinstance(error, str) else why_unreachable(domain, error, probe(cfg["host"]))))
        return 1
    print(f"OK: {base} works, with HTTPS")
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "test.html"
        page.write_text(TEST_PAGE)
        p = call(cfg, ["publish", str(page), "--title", "It works", "--for", "you", "--expires", "1d", "--button", "I see it", "--json"], capture_output=True)
    if p.returncode:
        print("BLOCKER: publishing failed: " + p.stderr.decode(errors="replace"))
        return 1
    link = json.loads(p.stdout)
    checks = [("the page opens", lambda: "It works" in fetch(link["url"], ctx)[1]),
              ("its content loads", lambda: "Your links work" in fetch(link["url"] + "/raw", ctx)[1]),
              ("unknown links are refused", lambda: fetch(base + "/" + "a" * 13, ctx)[0] == 404)]
    for name, check in checks:
        if not check():
            print(f"BLOCKER: failed: {name} ({link['url']})")
            return 1
        print(f"OK: {name}")
    print("OK: chat apps show a preview picture" if "og:image" in fetch(link["url"], ctx, "WhatsApp/2.23")[1]
          else "Note: links work, but have no preview picture (Pillow is missing on the server)")
    print(f"\nDONE. Open this on your phone (it works for one day):\n  {link['url']}")
    print(f"NEXT: after the button is tapped, `sharelink wait {link['id']}` prints the reply.")
    return 0


def cmd_uninstall(a) -> int:
    info = probe(a.host)
    upload(a.host, {})
    rc = run_installer(a.host, info, ["--uninstall", *(["--purge"] if a.purge else [])])
    if rc == 0:
        on_host(a.host, f"rm -rf ~/{REMOTE_DIR}")
        for name in ("config.json", "id_ed25519", "id_ed25519.pub"):
            (config_dir() / name).unlink(missing_ok=True)
    return rc


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="sharelink setup", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    host = "what you type after ssh (user@address or a name from ~/.ssh/config), or 'local'"
    p = sub.add_parser("probe", help="look at the server; changes nothing")
    p.add_argument("host", help=host)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("dns", help="check that the domain points to the server, or say which record to add")
    p.add_argument("host", help=host)
    p.add_argument("--domain", required=True)
    p.add_argument("--ip", help="the server's public IP, if it cannot be detected")
    p = sub.add_parser("install", help="install or update sharelink on the server")
    p.add_argument("host", help=host)
    p.add_argument("--domain", required=True)
    p.add_argument("--proxy", choices=["auto", "caddy", "nginx", "none"], default="auto")
    p.add_argument("--email", help="for certificate expiry notices (nginx only)")
    p.add_argument("--listen", help="private address to listen on when the web server runs in a container")
    p.add_argument("--internal-tls", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("connect", help="let this computer publish to a server that is already installed")
    p.add_argument("host", help=host)
    p = sub.add_parser("verify", help="check everything from the outside and print a test link")
    p.add_argument("--no-wait", action="store_true")
    p.add_argument("--insecure", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("uninstall", help="remove sharelink from the server; shared files stay unless --purge")
    p.add_argument("host", help=host)
    p.add_argument("--purge", action="store_true", help="also erase every shared file")
    a = ap.parse_args(argv)
    for value in (getattr(a, "host", ""), getattr(a, "domain", "")):
        if value.startswith("-"):
            ap.error("bad host or domain")
    if getattr(a, "domain", "") and not re.fullmatch(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z0-9-]{2,}", a.domain.lower()):
        ap.error("--domain is just the name, like files.example.com")
    try:
        return {"probe": cmd_probe, "dns": cmd_dns, "install": cmd_install, "connect": cmd_connect,
                "verify": cmd_verify, "uninstall": cmd_uninstall}[a.cmd](a)
    except subprocess.CalledProcessError as exc:
        print(f"BLOCKER: a command failed: {exc}", file=sys.stderr)
        return 1
