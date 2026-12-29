import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which("caddy"), "requires Caddy")
class CaddySite(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "Caddyfile"

    def render(self):
        script = Path(__file__).resolve().parents[1] / "server/caddy-site.sh"
        return subprocess.run(["sh", str(script), str(self.config), "files.example.test",
                               "tls internal", "^/robots", "127.0.0.1", "8858"],
                              capture_output=True, text=True)

    def listeners(self):
        config = json.loads(subprocess.check_output(
            ["caddy", "adapt", "--config", str(self.config)], stderr=subprocess.PIPE))
        return {addr for server in config["apps"]["http"]["servers"].values()
                for addr in server["listen"]}

    def test_imported_bind_survives_install_and_repeat(self):
        self.config.with_name("other").write_text(
            "other.example.test {\n bind 127.0.0.1\n respond ok\n}\n")
        self.config.write_text("import other\n")
        before = self.listeners()
        site = self.render()
        self.assertEqual(site.returncode, 0, site.stderr)
        self.config.write_text("import other\n" + site.stdout)
        self.assertEqual(self.listeners(), before)
        self.assertEqual(self.render().stdout, site.stdout)
        # Model another interface owning the same port without touching production.
        with socket.socket() as other, socket.socket() as web:
            other.bind(("127.0.0.2", 0))
            other.listen()
            web.bind((next(iter(self.listeners())).split(":")[0], other.getsockname()[1]))

    def test_default_and_ambiguous_listeners(self):
        self.config.touch()
        empty = self.render()
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.config.write_text(":80 {\n respond ok\n}\n")
        site = self.render()
        self.assertEqual(site.returncode, 0, site.stderr)
        self.config.write_text(site.stdout)
        self.assertEqual(self.listeners(), {":443"})
        self.config.write_text("a.test {\n bind 127.0.0.1\n respond ok\n}\n"
                               "b.test {\n bind 127.0.0.2\n respond ok\n}\n")
        result = self.render()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--proxy none", result.stderr)
        self.assertFalse(result.stdout)
