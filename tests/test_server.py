import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ["SHARELINK_BASE_URL"] = "https://files.example.test"

from sharelink import server as srvmod  # noqa: E402
from sharelink.store import ID_LEN, ShareError, Store, find_secrets, parse_expiry, slugify

HTML = b"""<!doctype html><html><body><h1>Voices</h1>
<audio controls src="data:audio/mpeg;base64,SUQzBAAAAAAAI1RTU0UAAAAPAAADTGF2ZjU4Ljc2LjEwMAAAAAAAAAAAAAAA//tQxAADB8AhSmxhIIEVCSiJrDCQBTcu3UrAIwUdkRgQbFAZC1CQEwTJ9mjRvBA4UOLD8nKVOWfh+UlK3z/177OXrfOdKl7pyn3Xf//WreyTRUoAWgBgkOAGbZHBgG1OF6zM82DWbZaUmMBptgQhGjsyYqc9ae9XFz280948NMBWInljyzsNRFLPWdnZGWrddDsjK1unuSrVN9jJsK8KuQtQCtMBjCEtImISdNKJOopIpBFpNSMbIHCSRpRR5iakjTiyzLhchUUBwCgyKiweBv/7UsQbg8isVNoMPMjAAAA0gAAABEVFGmgqK////9bP/6XCykxBTUUzLjEwMKqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq"></audio>
<script>console.log('hi')</script></body></html>"""


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state")
        self.src = Path(self.tmp.name) / "page.html"
        self.src.write_bytes(HTML)

    def tearDown(self):
        self.tmp.cleanup()

    def test_replace_keeps_link_and_swaps_bytes(self):
        f = self.store.publish(self.src, title="Plan", made_for="Rosa", buttons=["Yes"])
        self.store.record_open(f.id)
        new = Path(self.tmp.name) / "v2.html"
        new.write_bytes(b"<!doctype html><p>version two</p>")
        g = self.store.replace(f.id, new)
        self.assertEqual((g.id, g.slug, g.buttons, g.opens), (f.id, f.slug, ["Yes"], 1))
        self.assertEqual(self.store.blob_path(g).read_bytes(), new.read_bytes())
        self.assertNotEqual(g.sha256, f.sha256)
        png = Path(self.tmp.name) / "x.png"
        png.write_bytes(b"\x89PNG")
        with self.assertRaises(ShareError):
            self.store.replace(f.id, png)
        self.store.revoke(f.id)
        with self.assertRaises(ShareError):
            self.store.replace(f.id, new)

    def test_id_is_long_and_url_has_slug(self):
        f = self.store.publish(self.src, title="Caller voices", made_for="Alex")
        self.assertEqual(len(f.id), ID_LEN)
        self.assertGreaterEqual(ID_LEN * 5, 64)
        self.assertTrue(f.url().endswith(f"/{f.id}-caller-voices"))
        self.assertEqual(self.store.resolve(f.url()).id, f.id)
        self.assertEqual(self.store.resolve(f"{f.id}-whatever").id, f.id)

    def test_expiry(self):
        now = 1_000_000.0
        self.assertEqual(parse_expiry("30d", now), now + 30 * 86400)
        self.assertEqual(parse_expiry(None, now), now + 30 * 86400)
        self.assertIsNone(parse_expiry("never", now))
        self.assertEqual(parse_expiry("12h", now), now + 12 * 3600)
        with self.assertRaises(ShareError):
            parse_expiry("soon", now)

    def test_secret_scan_refuses(self):
        for secret in (
            b"-----BEGIN OPENSSH PRIVATE KEY-----",
            b"key = AKIA" + b"ABCDEFGHIJKLMNOP",
            b"sk_" + b"live_" + b"a" * 24,
            b"password: hunter2hunter2",
            b"https://user:longpassword@example.com/x",
            b"ghp_" + b"a" * 36,
        ):
            self.src.write_bytes(b"<html>" + secret + b"</html>")
            with self.assertRaises(ShareError, msg=secret):
                self.store.publish(self.src, title="t", made_for="x")

    def test_data_uris_do_not_trip_scanner(self):
        self.assertEqual(find_secrets(HTML), [])

    def test_limits(self):
        with self.assertRaises(ShareError):
            self.store.publish(self.src, title="t", made_for="x", buttons=["a", "b", "c", "d"])
        with self.assertRaises(ShareError):
            self.store.publish(self.src, title="t", made_for="")
        with self.assertRaises(ShareError):
            self.store.publish(self.src, title="t", made_for="x", external_origins=["http://insecure.example"])
        with self.assertRaises(ShareError):
            self.store.publish(self.src, title="t", made_for="x", external_origins=["https://files.example.test"])
        bad = Path(self.tmp.name) / "x.exe"
        bad.write_bytes(b"MZ")
        with self.assertRaises(ShareError):
            self.store.publish(bad, title="t", made_for="x")

    def test_slugify(self):
        self.assertEqual(slugify("Caller Voices — Dec 4!"), "caller-voices-dec-4")
        self.assertEqual(slugify("   "), "file")


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state")
        self.src = Path(self.tmp.name) / "page.html"
        self.src.write_bytes(HTML)
        self.httpd = srvmod.make_server(self.store, "127.0.0.1", 0)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data

    def tap(self, f, payload, ip="203.0.113.9"):
        return self.req("POST", f"{f.path}/reply", json.dumps(payload),
                        {"Content-Type": "application/json", "X-Forwarded-For": ip})

    def test_chrome_and_raw_headers(self):
        f = self.store.publish(self.src, title="Caller voices", made_for="Alex")
        st, h, body = self.req("GET", f.path)
        self.assertEqual(st, 200)
        self.assertEqual(h["cache-control"], "no-store")
        self.assertIn("noindex", h["x-robots-tag"])
        self.assertNotIn("set-cookie", h)
        self.assertIn(b"Made for Alex", body)
        self.assertIn(b"None. This page cannot contact any outside service.", body)
        self.assertIn(f'src="{f.path}/raw"'.encode(), body)
        st, h, body = self.req("GET", f"{f.path}/raw")
        self.assertEqual(st, 200)
        self.assertEqual(body, HTML)
        csp = h["content-security-policy"]
        self.assertIn("connect-src 'none'", csp)
        self.assertIn("media-src data: blob:", csp)
        self.assertIn("sandbox allow-scripts", csp)
        self.assertNotIn("allow-same-origin", csp)
        self.assertIn("frame-ancestors 'self'", csp)
        self.assertEqual(self.store.resolve(f.id).opens, 1)  # raw does not count

    def test_frame_ancestors_env_allows_dashboard_origin(self):
        f = self.store.publish(self.src, title="t", made_for="x")
        _, h, _ = self.req("GET", f.path)
        self.assertIn("frame-ancestors 'none'", h["content-security-policy"])
        os.environ["SHARELINK_FRAME_ANCESTORS"] = "https://dash.example.test javascript:x *"
        try:
            _, h, _ = self.req("GET", f.path)
            self.assertIn("frame-ancestors https://dash.example.test", h["content-security-policy"])
            self.assertNotIn("'none'", h["content-security-policy"].split("frame-ancestors")[1])
            _, h, _ = self.req("GET", f"{f.path}/raw")
            self.assertIn("frame-ancestors 'self' https://dash.example.test;", h["content-security-policy"])
            self.assertNotIn("javascript:", h["content-security-policy"])
            self.assertNotIn(" *", h["content-security-policy"])
        finally:
            del os.environ["SHARELINK_FRAME_ANCESTORS"]

    def test_external_allow_list_in_csp(self):
        f = self.store.publish(self.src, title="t", made_for="x", external_origins=["https://fonts.example.com"])
        _, h, body = self.req("GET", f"{f.path}/raw")
        self.assertIn("connect-src https://fonts.example.com", h["content-security-policy"])
        _, _, body = self.req("GET", f.path)
        self.assertIn(b"https://fonts.example.com", body)

    def test_unknown_revoked_expired(self):
        self.assertEqual(self.req("GET", "/aaaaaaaaaaaaa-nope")[0], 404)
        self.assertEqual(self.req("GET", "/")[0], 404)
        f = self.store.publish(self.src, title="t", made_for="x")
        self.store.revoke(f.id)
        self.assertEqual(self.req("GET", f.path)[0], 410)
        self.assertEqual(self.req("GET", f"{f.path}/raw")[0], 410)
        g = self.store.publish(self.src, title="t", made_for="x", expires="1m", now=time.time() - 120)
        self.assertEqual(self.req("GET", g.path)[0], 410)
        d = self.store.publish(self.src, title="t", made_for="x")
        self.store.delete(d.id)
        self.assertFalse(self.store.blob_path(d).exists())
        self.assertEqual(self.req("GET", d.path)[0], 410)

    def test_private_needs_owner_key(self):
        f = self.store.publish(self.src, title="t", made_for="x", private=True)
        self.assertEqual(self.req("GET", f.path)[0], 404)
        self.assertEqual(self.req("GET", f"{f.path}/raw")[0], 404)
        self.assertEqual(self.req("GET", f"{f.path}?k=wrong")[0], 404)
        st, _, body = self.req("GET", f"{f.path}?k={f.owner_key}")
        self.assertEqual(st, 200)
        self.assertIn(f"/raw?k={f.owner_key}".encode(), body)
        # The key URL opens with no sign-in, so the details row must not claim owner-only access.
        self.assertIn(b"Anyone with the full private link", body)
        self.assertNotIn(b"Only the owner", body)
        self.assertEqual(self.req("GET", f"{f.path}/raw?k={f.owner_key}")[0], 200)
        self.assertEqual(self.store.resolve(f.id).opens, 0)  # owner views don't count

    def test_reply_buttons_one_reply_per_option(self):
        f = self.store.publish(self.src, title="Pick", made_for="Kim", buttons=["Approve", "Change it"])
        st, _, body = self.tap(f, {"option": 0})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body)["first"])
        st, _, body = self.tap(f, {"label": "approve"})
        self.assertFalse(json.loads(body)["first"])
        self.assertEqual(self.tap(f, {"option": 5})[0], 400)
        self.assertEqual(self.tap(f, {"label": "free text!"})[0], 400)
        self.assertEqual(self.req("POST", f"{f.path}/reply", b"x" * 2000, {"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.store.taps(f.id)[0]["count"], 2)
        new = self.store.replies(new_only=True)
        self.assertEqual([(r["kind"], r["label"]) for r in new], [("button", "Approve")])
        self.store.mark_seen(new)
        self.assertEqual(self.store.replies(new_only=True), [])
        self.assertEqual(len(self.store.replies(f.id)), 1)

    def test_reply_note_is_kept(self):
        f = self.store.publish(self.src, title="Pick", made_for="Rosa", buttons=["Yes"])
        st, _, body = self.tap(f, {"option": 0, "note": 'plan + "domain"\n$288 per month ' + "x" * 400})
        self.assertEqual(st, 200)
        note = self.store.replies(f.id)[0]["note"]
        self.assertTrue(note.startswith("plan + 'domain' $288 per month"))
        self.assertLessEqual(len(note), 240)
        f2 = self.store.publish(self.src, title="Pick", made_for="Rosa", buttons=["Yes"])
        self.assertEqual(self.tap(f2, {"option": 0, "note": {"a": 1}})[0], 200)
        self.assertEqual(self.store.replies(f2.id)[0]["note"], "")

    def test_rate_limit(self):
        f = self.store.publish(self.src, title="Pick", made_for="S", buttons=["A"])
        codes = [self.tap(f, {"option": 0}, ip="198.51.100.7")[0] for _ in range(8)]
        self.assertEqual(codes[:6], [200] * 6)
        self.assertEqual(codes[6:], [429, 429])

    def test_reply_disabled_without_buttons(self):
        f = self.store.publish(self.src, title="t", made_for="x")
        self.assertEqual(self.tap(f, {"option": 0})[0], 404)

    def test_direct_files_and_ranges(self):
        png = Path(self.tmp.name) / "a.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
        f = self.store.publish(png, title="Shot", made_for="x")
        st, h, body = self.req("GET", f.path)
        self.assertEqual((st, h["content-type"]), (200, "image/png"))
        self.assertIn("sandbox", h["content-security-policy"])
        st, h, body = self.req("GET", f.path, headers={"Range": "bytes=0-3"})
        self.assertEqual((st, body, h["content-range"]), (206, b"\x89PNG", "bytes 0-3/108"))
        self.assertEqual(self.req("GET", f"{f.path}/raw")[0], 404)

    def test_native_video_player_can_request_its_own_private_media(self):
        video = Path(self.tmp.name) / "clip.mp4"
        video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(32))
        f = self.store.publish(video, title="Film", made_for="QA", private=True)
        path = f"{f.path}?k={f.owner_key}"
        for request_headers in ({}, {"Range": "bytes=0-1"}):
            with self.subTest(headers=request_headers):
                self.assertEqual(self.req("GET", f.path, headers=request_headers)[0], 404)
                status, headers, data = self.req("GET", path, headers=request_headers)
                self.assertEqual(status, 206 if request_headers else 200)
                self.assertEqual(data, video.read_bytes()[:2] if request_headers else video.read_bytes())
                self.assertEqual(headers["content-type"], "video/mp4")
                self.assertEqual(headers["cross-origin-resource-policy"], "same-origin")
                self.assertEqual(headers["x-content-type-options"], "nosniff")
                self.assertNotIn("access-control-allow-origin", headers)
                csp = headers["content-security-policy"]
                self.assertIn("default-src 'none'", csp)
                self.assertIn("media-src 'self'", csp)
                self.assertIn("frame-ancestors 'self'", csp)
                self.assertNotIn("sandbox", csp)
                self.assertNotIn("allow-scripts", csp)

    def _card(self):
        from sharelink import preview
        return preview.render_card(Path(self.tmp.name) / "card.png", title="Caller voices", subtitle="Made for Alex", kind="Audio page")

    def test_link_preview_tags_and_cascade(self):
        f = self.store.publish(self.src, title="Caller voices", made_for="Alex", description="Eight voices")
        f = self.store.attach_preview(f, self._card())
        prev = self.store.get(f.preview_id)
        self.assertEqual(prev.parent_id, f.id)
        self.assertEqual(prev.expires_at, f.expires_at)
        self.assertEqual([x.id for x in self.store.list()], [f.id])  # cards are hidden from list
        st, _, body = self.req("GET", f.path, headers={"User-Agent": "WhatsApp/2.23.20.0 A"})
        self.assertIn(f'property="og:image" content="{prev.url()}"'.encode(), body)
        self.assertIn(b'property="og:title" content="Caller voices"', body)
        self.assertIn(b'property="og:description" content="Eight voices"', body)
        self.assertIn(b'summary_large_image', body)
        self.assertEqual(self.store.resolve(f.id).opens, 0)  # preview bots are not opens
        st, h, img = self.req("GET", prev.path)
        self.assertEqual((st, h["content-type"]), (200, "image/png"))
        self.assertTrue(img.startswith(b"\x89PNG"))
        self.assertEqual(h["cross-origin-resource-policy"], "cross-origin")
        _, h2, _ = self.req("GET", f"{f.path}/raw")
        self.assertEqual(h2["cross-origin-resource-policy"], "same-origin")
        self.store.revoke(f.id)
        self.assertEqual(self.req("GET", prev.path)[0], 410)

    def test_private_switch_revokes_public_preview_and_serves_generic_artwork(self):
        f = self.store.publish(self.src, title="Private draft title", made_for="Private recipient",
                               description="Private draft description")
        f = self.store.attach_preview(f, self._card())
        pid = f.preview_id
        f = self.store.set_access(f.id, True)
        self.assertEqual(self.req("GET", f"/{pid}-preview")[0], 410)
        for query in ("", "?k=wrong"):
            status, _, denied = self.req("GET", f.path + query)
            self.assertEqual(status, 404)
            self.assertNotIn(b"og:image", denied)
        owner_query = f"?k={f.owner_key}"
        status, _, body = self.req("GET", f.path + owner_query, headers={"User-Agent": "WhatsApp/2.23.20.0 A"})
        self.assertEqual(status, 200)
        self.assertIn(b"<title>Private draft title</title>", body)
        tags = body.split(b"</title>", 1)[1].split(b"<style", 1)[0]
        self.assertIn(b'property="og:title" content="Private share"', tags)
        self.assertIn(f'property="og:image" content="{srvmod.base_url()}{srvmod.PRIVATE_PREVIEW_ROUTE}"'.encode(), tags)
        for private_value in (f.title, f.made_for, f.description, f.owner_key, f.path, pid):
            self.assertNotIn(private_value.encode(), tags)
        raw_status, _, raw = self.req("GET", f"{f.path}/raw" + owner_query)
        self.assertEqual((raw_status, raw), (200, HTML))
        status, headers, image = self.req("GET", srvmod.PRIVATE_PREVIEW_ROUTE)
        self.assertEqual((status, headers["content-type"]), (200, "image/jpeg"))
        self.assertEqual(headers["cross-origin-resource-policy"], "cross-origin")
        self.assertTrue(image.startswith(b"\xff\xd8"))
        with self.assertRaises(ShareError):
            self.store.attach_preview(f, self._card())
        self.store.revoke(f.id)
        self.assertEqual(self.req("GET", f.path + owner_query)[0], 410)

    def test_explicit_private_card_uses_separate_key_and_copy(self):
        f = self.store.publish(self.src, title="Secret draft", made_for="Private recipient", private=True)
        f = self.store.attach_preview(f, self._card(), private_title="A & B", private_description="Stories")
        card = self.store.get(f.preview_id)
        self.assertEqual(card.expires_at, f.expires_at)
        self.assertEqual(self.req("GET", f.path + "?k=" + card.owner_key)[0], 404)
        self.assertEqual(self.req("GET", card.path)[0], 404)
        image = card.path + "?k=" + card.owner_key
        self.assertEqual(self.req("GET", image)[0], 200)
        page = f.path + "?k=" + f.owner_key
        tags = self.req("GET", page)[2].split(b"</title>")[1].split(b"<style")[0]
        for value in (card.owner_url(), "A &amp; B", "Stories"):
            self.assertIn(value.encode(), tags)
        for value in (f.owner_key, f.title, f.made_for):
            self.assertNotIn(value.encode(), tags)
        self.store.set_access(f.id, True)
        self.assertEqual(self.req("GET", image)[0], 410)
        self.assertIn(b'content="Private share"', self.req("GET", page)[2])

    def test_private_pdf_chat_card_and_native_download(self):
        src = self.src.with_suffix(".pdf")
        src.write_bytes(b"%PDF-1.4 hidden content")
        f = self.store.publish(src, title="Private draft", made_for="Recipient", private=True)
        page = f.path + "?k=" + f.owner_key
        headers = {"User-Agent": "WhatsApp/2.24.1 i"}
        self.assertEqual(self.req("GET", f.path, headers=headers)[0], 404)
        self.assertIn(b"Private share", self.req("GET", page, headers=headers)[2])
        f = self.store.attach_preview(f, self._card(), private_title="Safe", private_description="Summary")
        card = self.store.get(f.preview_id)
        status, _, body = self.req("GET", page, headers=headers)
        self.assertEqual(status, 200)
        for value in (card.owner_url(), "Safe", "Summary"):
            self.assertIn(value.encode(), body)
        for value in (f.owner_key, f.title, f.made_for, "hidden content"):
            self.assertNotIn(value.encode(), body)
        self.assertEqual(self.req("GET", card.path, headers=headers)[0], 404)
        self.assertEqual(self.req("GET", page)[2], src.read_bytes())
        self.assertEqual(self.req("GET", page, headers={"Range": "bytes=0-3"})[2], b"%PDF")

    def test_private_mp4_card_is_opt_in_and_keeps_native_playback(self):
        src = self.src.with_suffix(".mp4")
        src.write_bytes(b"private film bytes")
        f = self.store.publish(src, title="Draft title", made_for="Recipient", private=True)
        page = f.path + "?k=" + f.owner_key
        bot = {"User-Agent": "WhatsApp/2.24.1 i"}
        self.assertEqual(self.req("GET", page, headers=bot)[2], src.read_bytes())
        image = self._card()
        with self.assertRaises(ShareError):
            self.store.attach_preview(f, image, private_title="Film")
        f = self.store.attach_preview(f, image, private_title="A & B", private_description="A short film")
        card = self.store.get(f.preview_id)
        self.assertEqual(self.req("GET", f.path, headers=bot)[0], 404)
        self.assertEqual(self.req("GET", f.path + "?k=" + card.owner_key, headers=bot)[0], 404)
        self.assertEqual(self.req("GET", card.path, headers=bot)[0], 404)
        artwork = card.path + "?k=" + card.owner_key
        self.assertEqual(self.req("GET", artwork, headers=bot)[2], image.read_bytes())
        for ua in ("WhatsApp/2.24.1 i", "WhatsApp/2.24.1 A", "facebookexternalhit/1.1"):
            status, meta, body = self.req("GET", page, headers={"User-Agent": ua, "Range": "bytes=0-65535"})
            self.assertEqual(status, 200)
            self.assertIn("text/html", meta["content-type"])
            self.assertIn("User-Agent", meta["vary"])
            for value in (card.owner_url(), "A &amp; B", "A short film"):
                self.assertIn(value.encode(), body)
            for value in (f.owner_key, f.title, f.made_for, "private film bytes"):
                self.assertNotIn(value.encode(), body)
        self.assertEqual(self.req("GET", page)[2], src.read_bytes())
        for headers in ({}, {**bot, "Sec-Fetch-Dest": "video"}, {**bot, "Accept": "video/mp4"},
                        {**bot, "Sec-Fetch-Mode": "navigate"}):
            status, meta, body = self.req("GET", page, headers={**headers, "Range": "bytes=8-11"})
            self.assertEqual((status, meta["content-type"], body), (206, "video/mp4", b"film"))
            self.assertIn("User-Agent", meta["vary"])
        self.store.set_access(f.id, True)
        self.assertEqual(self.req("GET", artwork, headers=bot)[0], 410)
        self.assertEqual(self.req("GET", page, headers=bot)[2], src.read_bytes())

    def test_replacing_preview_retires_old_card(self):
        f = self.store.attach_preview(self.store.publish(self.src, title="T", made_for="x"), self._card())
        old = f.preview_id
        f = self.store.attach_preview(f, self._card())
        self.assertNotEqual(old, f.preview_id)
        self.assertEqual(self.req("GET", f"/{old}-preview")[0], 410)
        self.assertEqual(self.req("GET", f"/{f.preview_id}-preview")[0], 200)

    def test_robots(self):
        st, _, body = self.req("GET", "/robots.txt")
        self.assertEqual((st, body), (200, b"User-agent: *\nDisallow: /\n"))

    def test_item_answers(self):
        f = self.store.publish(self.src, title="Tickets", made_for="Team", private=True)
        path = f"{f.path}/reply?k={f.owner_key}"
        def post(payload, p=path):
            st, _, body = self.req("POST", p, json.dumps(payload), {"Content-Type": "application/json"})
            return st, json.loads(body)
        self.assertEqual(post({"item": "400", "answer": "ok"})[0], 404)
        self.assertNotIn(b"share-answers", self.req("GET", f"{f.path}/raw?k={f.owner_key}")[2])
        self.src.write_text('<p data-share-answer="400"></p><p data-share-answer="396"></p>')
        self.store.replace(f.id, self.src)
        self.assertIn(b"share-answers", self.req("GET", f"{f.path}/raw?k={f.owner_key}")[2])
        self.src.write_text('<p data-share-answer="bad id"></p>')
        with self.assertRaises(ShareError):
            self.store.replace(f.id, self.src)
        self.assertNotEqual(post({"item": "400", "answer": "ok"}, f"{f.path}/reply")[0], 200)
        self.assertEqual(post({"item": "999", "answer": "ok"})[0], 400)
        self.assertEqual(post({"item": "400", "answer": "maybe"})[0], 400)
        self.assertEqual(post({"item": "400", "answer": "question", "note": "  "})[0], 400)
        self.assertEqual(post({"item": "400", "answer": "ok"})[0], 200)
        for n in ("</script><script>x()</script>", "Second\nquestion"):
            self.assertEqual(post({"item": "400", "answer": "question", "note": n})[0], 200)
        self.assertEqual([r["kind"] for r in self.store.replies(f.id)], ["ok", "question", "question"])
        self.assertEqual([(a["item"], a["note"]) for a in self.store.answers(f.id)], [("400", "Second question")])
        self.assertEqual(len(self.store.answers(f.id, history=True)), 3)
        post({"item": "396", "answer": "question", "note": "</script><b>"})
        page = self.req("GET", f"{f.path}?k={f.owner_key}")[2].decode()
        self.assertIn("Second question", page)
        self.assertNotIn("</script><b>", page)
        self.assertEqual(post({"item": "400", "answer": "clear"})[0], 200)
        self.assertEqual([a["item"] for a in self.store.answers(f.id)], ["396"])


if __name__ == "__main__":
    unittest.main()
