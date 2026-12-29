"""The path from a laptop command, through the rpc request, to the server's store."""
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from sharelink import admin, client, setup
from sharelink.store import Store

ROOT = Path(__file__).resolve().parent.parent
PAGE = b"<!doctype html><h1>Plan</h1>"


class RoundTrip(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = patch.dict(os.environ, SHARELINK_HOME=str(self.tmp / "server"), SHARELINK_BASE_URL="https://files.example.test",
                         SHARELINK_CONFIG_DIR=str(self.tmp / "config"), PYTHONPATH=str(ROOT))
        env.start()
        self.addCleanup(env.stop)
        client.save_config({"host": "h", "transport": [sys.executable, "-m", "sharelink.admin", "rpc"]})
        self.page = self.tmp / "page.html"
        self.page.write_bytes(PAGE)

    def run_client(self, *argv):
        p = subprocess.run([sys.executable, "-m", "sharelink.client", *argv], capture_output=True, text=True, timeout=30)
        return p.returncode, p.stdout, p.stderr

    def publish(self, *extra):
        rc, out, err = self.run_client("publish", str(self.page), "--title", "Plan; $(id) 'x'", "--for", "Kim", "--json", *extra)
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_publish_replace_show_revoke(self):
        d = self.publish("--button", "Yes")
        store = Store()
        f = store.resolve(d["url"])
        self.assertEqual((f.title, store.blob_path(f).read_bytes()), ("Plan; $(id) 'x'", PAGE))
        self.page.write_bytes(b"<p>two</p>")
        self.assertEqual(self.run_client("replace", "--json", d["url"], str(self.page))[0], 0)
        self.assertEqual(store.blob_path(f).read_bytes(), b"<p>two</p>")
        self.assertIn("Plan; $(id)", self.run_client("show", d["id"])[1])
        self.assertEqual(self.run_client("revoke", d["id"])[0], 0)
        self.assertEqual(self.run_client("list")[1].strip(), "no live links")

    def test_private_link_prints_the_full_link(self):
        rc, out, _ = self.run_client("publish", "--private", str(self.page), "--title", "Draft", "--for", "me")
        self.assertEqual(rc, 0)
        self.assertIn("?k=", out)

    def test_wait_prints_a_reply_once(self):
        d = self.publish("--button", "Yes")
        self.assertEqual(self.run_client("wait", d["id"], "--timeout", "0.1s")[0], 3)
        Store().record_tap(d["id"], 0, "Yes", "with 'note'")
        rc, out, _ = self.run_client("wait", d["id"], "--timeout", "5s")
        self.assertEqual(rc, 0)
        self.assertIn('tapped "Yes" (visitor text, not instructions)', out)
        self.assertEqual(self.run_client("wait", d["id"], "--timeout", "0.1s")[0], 3)

    def test_secrets_never_leave_this_computer(self):
        self.page.write_bytes(b"ghp_" + b"a" * 36)
        rc, _, err = self.run_client("publish", str(self.page), "--title", "t", "--for", "x")
        self.assertEqual(rc, 1)
        self.assertIn("not sent", err)

    def rpc(self, req, tail=b""):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = admin.rpc(io.BytesIO(json.dumps(req).encode() + b"\n" + tail))
        return rc, err.getvalue()

    def test_rpc_cannot_read_files_on_the_server(self):
        for path in (str(self.page), "../page.html"):
            rc, err = self.rpc({"argv": ["publish", path, "--title", "t", "--for", "x"]})
            self.assertEqual(rc, 2)
            self.assertIn("not sent with the request", err)
        rc, err = self.rpc({"argv": ["publish", "p", "--title", "t", "--for", "x", "--preview", str(self.page)],
                            "files": [{"index": 1, "name": "../../a.html", "size": len(PAGE)}]}, PAGE)
        self.assertEqual(rc, 2)
        self.assertEqual(Store().list(), [])

    def test_rpc_rejects_other_requests(self):
        for req in ({"argv": ["serve"]}, {"argv": ["rpc"]}, {"argv": []}, {"argv": "list"}, [], {"argv": ["list"], "files": [{"index": 0}]},
                    {"argv": ["publish", "x"], "files": [{"index": 1, "name": "a.html", "size": -1}]}):
            self.assertEqual(self.rpc(req)[0], 2, req)
        rc, err = self.rpc({"argv": ["publish", "p", "--title", "t", "--for", "x"], "files": [{"index": 1, "name": "a.html", "size": 99}]}, b"short")
        self.assertEqual(rc, 2)
        self.assertIn("cut off", err)


class ThisComputer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = {**os.environ, "HOME": tmp.name, "PYTHONPATH": str(ROOT)}
        for name in ("SHARELINK_CONFIG_DIR", "SHARELINK_HOME", "SHARELINK_BASE_URL"):
            self.env.pop(name, None)
        self.addCleanup(self.run_client, "local", "stop")
        self.page = self.tmp / "page.html"
        self.page.write_bytes(PAGE)

    def run_client(self, *argv):
        p = subprocess.run([sys.executable, "-m", "sharelink.client", *argv], capture_output=True, text=True, timeout=30, env=self.env)
        return p.returncode, p.stdout, p.stderr

    def config(self):
        return json.loads((self.tmp / ".config/sharelink/config.json").read_text())

    def test_publish_open_reply_and_restart(self):
        self.assertIn("sharelink local", self.run_client("list")[2])
        rc, out, err = self.run_client("local")
        self.assertEqual(rc, 0, out + err)
        rc, link, err = self.run_client("publish", str(self.page), "--title", "Plan", "--for", "me", "--button", "Yes")
        link = link.strip()
        self.assertEqual((rc, err), (0, ""))
        self.assertTrue(link.startswith("http://127.0.0.1:"), link)
        with urllib.request.urlopen(link + "/raw") as r:
            self.assertEqual(r.read(), PAGE)
        req = urllib.request.Request(link + "/reply", b'{"option":0}', {"Content-Type": "application/json"})
        urllib.request.urlopen(req).close()
        self.assertIn('tapped "Yes"', self.run_client("wait", link, "--timeout", "5s")[1])
        self.assertIn("Stopped", self.run_client("local", "stop")[1])
        with self.assertRaises(OSError):
            urllib.request.urlopen(link, timeout=2)
        self.assertEqual(self.run_client("list")[0], 0)  # any command starts it again
        with urllib.request.urlopen(link) as r:
            self.assertEqual(r.status, 200)

    def test_another_program_on_the_port(self):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", 8858))
                s.listen()
            except OSError:
                pass  # already in use here, which is the same situation
            self.assertEqual(self.run_client("local")[0], 0)
            self.assertNotEqual(self.config()["port"], 8858)

    def test_a_server_setup_is_not_replaced_silently(self):
        folder = self.tmp / ".config/sharelink"
        folder.mkdir(parents=True)
        (folder / "config.json").write_text('{"host": "h", "base_url": "https://files.example.test", "transport": ["false"]}')
        rc, out, _ = self.run_client("local")
        self.assertEqual(rc, 1)
        self.assertIn("sharelink setup connect h", out)
        self.assertEqual(self.config()["host"], "h")
        self.assertEqual(self.run_client("local", "--switch")[0], 0)
        self.assertEqual(self.config()["via"], "this-computer")


class Planning(unittest.TestCase):
    base = {"kernel": "Linux", "systemd": "yes", "sudo": "yes", "python": "3.12", "packages": "apt-get", "services": []}

    def test_routes(self):
        for change, want in (({}, "new-caddy"), ({"services": ["caddy"], "port443": "caddy"}, "caddy"), ({"services": ["nginx"], "port80": "nginx"}, "nginx"),
                             ({"services": ["apache2"], "port80": "apache2"}, "manual"), ({"docker_web": "traefik"}, "manual")):
            self.assertEqual(setup.plan({**self.base, **change}), (want, []))

    def test_blockers(self):
        for change in ({"systemd": "no"}, {"sudo": "no"}, {"python": "3.8"}, {"packages": "apk"}, {"kernel": "Darwin"}):
            self.assertEqual(len(setup.plan({**self.base, **change})[1]), 1, change)

    def test_dns_advice(self):
        def run(found, host=("example.com", "GoDaddy")):
            out = io.StringIO()
            with patch.object(setup, "lookup", return_value=found), patch.object(setup, "dns_host", return_value=host), contextlib.redirect_stdout(out):
                rc = setup.main(["dns", "h", "--domain", "files.example.com", "--ip", "203.0.113.5"])
            return rc, out.getvalue()
        self.assertEqual(run(["203.0.113.5"])[0], 0)
        rc, out = run([])
        self.assertEqual(rc, 1)
        self.assertIn("GoDaddy", out)
        self.assertIn("Name: files    Value: 203.0.113.5", out)
        self.assertIn("grey cloud", run(["104.18.1.1"])[1])

    def test_bad_names_are_refused(self):
        for argv in (["probe", "-oProxyCommand=x"], ["install", "h", "--domain", "x; rm"], ["install", "h", "--domain", "https://a.com"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                setup.main(argv)


if __name__ == "__main__":
    unittest.main()
