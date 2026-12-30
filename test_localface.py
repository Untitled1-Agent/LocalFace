"""Network-independent tests. All fixture data is synthetic."""

import errno
import hmac
import http.client
import json
import os
import secrets
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

os.environ["ADMIN_KEY"] = secrets.token_urlsafe(16)
import server


class Library(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        server.ROOT = Path(folder.name)
        self.model = server.ROOT / "Sample"
        self.model.mkdir()
        (self.model / "weights.gguf").write_bytes(b"0123456789")

    def get(self, path, headers=None, data=None):
        with_connection = http.client.HTTPConnection(
            *self.httpd.server_address, timeout=5
        )
        try:
            with_connection.request(
                "POST" if data is not None else "GET",
                path,
                json.dumps(data) if data is not None else None,
                headers or {},
            )
            res = with_connection.getresponse()
            return res.status, res.read()
        finally:
            with_connection.close()

    def deletion(self):
        item = next(m for m in server.catalog("") if m["id"] == "Sample")
        return {"id": item["id"], "deleteToken": item["deleteToken"]}

    def test_delete_model(self):
        other = server.ROOT / "Other"
        other.mkdir()
        (other / "keep").write_text("keep")
        (self.model / ".localface.json").write_text('{"title":"Test"}')
        (self.model / "nested").mkdir()
        (self.model / "nested" / "config").write_text("{}")
        data = self.deletion()
        headers = {"X-Admin-Key": server.KEY}
        self.assertEqual(self.get("/api/delete", {}, data)[0], 403)
        for name in ("..", "Sample/nested", "../Other"):
            self.assertEqual(self.get("/api/delete", headers, dict(data, id=name))[0], 400)
        with server.reading("Sample"):
            self.assertEqual(self.get("/api/delete", headers, data)[0], 409)
        with server.LOCK:
            self.assertEqual(self.get("/api/delete", headers, data)[0], 409)
        self.assertEqual(self.get("/api/delete", headers, data)[0], 200)
        self.assertFalse(self.model.exists())
        self.assertEqual((other / "keep").read_text(), "keep")
        self.assertEqual(self.get("/api/delete", headers, data)[0], 409)

    def test_delete_conflicts(self):
        data = self.deletion()
        weights = self.model / "weights.gguf"
        weights.write_text("changed")
        with self.assertRaises(server.DeleteConflict):
            server.delete_model(data)
        for name in (".hidden", "unfinished.part", "link"):
            extra = self.model / name
            if name == "link":
                extra.symlink_to(weights)
            else:
                extra.touch()
            with self.assertRaises(server.DeleteConflict):
                server.delete_model(self.deletion())
            extra.unlink()
        other = server.ROOT / "Other"
        other.mkdir()
        (other / ".localface.json").write_text('{"draft":"Sample"}')
        with self.assertRaises(server.DeleteConflict):
            server.delete_model(self.deletion())
        self.assertEqual(weights.read_text(), "changed")

    def test_scoped_model_routes(self):
        import io
        import hashlib
        import time

        headers = {"X-Admin-Key": server.KEY}
        body = b"model fixture"
        row = dict(repo="fixture/model", vpn="pia", hfAccount=False)
        self.assertEqual(self.get("/api/hub-preview", {}, row)[0], 403)
        self.assertEqual(
            self.get("/api/hub-preview", headers, dict(row, vpn="invalid"))[0], 400
        )
        self.assertEqual(self.get("/api/hub-import", headers, row)[0], 400)

        for endpoint in ("/api/import", "/api/preview"):
            for options in (dict(vpn="pia"), dict(hfAccount=True), dict(hubRoute=True)):
                data = dict(repo="fixture/model", **options)
                self.assertEqual(self.get(endpoint, headers, data)[0], 400)

        def upstream(url):
            if "/api/models/" in url:
                return io.BytesIO(
                    json.dumps(
                        dict(
                            sha="a" * 40,
                            siblings=[
                                dict(
                                    rfilename="test.gguf",
                                    size=len(body),
                                    lfs=dict(sha256=hashlib.sha256(body).hexdigest()),
                                )
                            ],
                        )
                    ).encode()
                )
            self.assertTrue(url.endswith("/test.gguf"))
            res = io.BytesIO(body)
            res.getheader = lambda name, default=None: (
                str(len(body)) if name.lower() == "content-length" else default
            )
            return res

        with (
            patch("hub_access.Route.get", side_effect=upstream) as fetch,
            patch.object(
                server,
                "upstream",
                side_effect=AssertionError("unexpected direct download"),
            ),
        ):
            self.assertEqual(self.get("/api/hub-preview", headers, row)[0], 200)
            job = dict(
                row,
                id="Routed",
                kind="language",
                files=["test.gguf"],
                revision="a" * 40,
                confirm=True,
            )
            self.assertEqual(self.get("/api/hub-import", headers, job)[0], 202)
            for _ in range(100):
                if not server.LOCK.locked():
                    break
                time.sleep(0.02)
            self.assertEqual(server.TASK["state"], "complete", server.TASK)
            self.assertEqual((server.ROOT / "Routed/test.gguf").read_bytes(), body)
            self.assertEqual(fetch.call_count, 3)

    def test_update_auth_and_schedule(self):
        headers = {"X-Admin-Key": server.KEY}
        with patch.dict(server.UPDATES, clear=False):
            self.assertFalse(server.start_updates(scheduled=True))
            self.assertEqual(self.get("/api/updates", {}, {"enabled": True})[0], 403)
            self.assertEqual(
                self.get(
                    "/api/updates",
                    headers,
                    {"check": True, "url": "https://example.com"},
                )[0],
                400,
            )
            self.assertEqual(
                self.get("/api/updates", headers, {"enabled": True})[0], 200
            )
            self.assertTrue(server.read_updates()["enabled"])
            with patch.object(server, "KEY", "rotated"):
                self.assertEqual(server.read_updates(), {})
            with server.LOCK:
                self.assertFalse(server.start_updates(scheduled=True))
                self.assertEqual(
                    self.get("/api/updates", headers, {"check": True})[0], 409
                )
            with patch.object(server, "upstream", side_effect=TimeoutError()):
                self.assertTrue(server.start_updates(scheduled=True))
                self.assertTrue(server.LOCK.acquire(timeout=4))
                server.LOCK.release()
                self.assertFalse(server.start_updates(scheduled=True))
                info = json.loads(self.get("/api/updates")[1])
                self.assertFalse(info["running"])
                self.assertTrue(info["results"][0]["skipped"])
            (server.ROOT / ".localface-updates").write_text('{"enabled":true}')
            self.assertEqual(server.read_updates(), {})

    def test_stable_release_policy(self):
        policy = server.releases
        for key, spec in server.PACKAGES.items():
            if not key.startswith("Runtime-") or "ComfyUI" in key:
                continue
            family, version = policy.identify(key)
            self.assertFalse(policy.newer(key, key))
            asset = dict(
                name=spec["name"],
                size=spec["size"],
                digest="sha256:" + spec["sha"],
                state="uploaded",
                browser_download_url=spec["url"],
            )
            data = dict(
                draft=False,
                prerelease=False,
                tag_name=spec["url"].split("/")[-2],
                assets=[asset],
            )
            self.assertEqual(policy.package(family, data, version), (key, spec))
            if family == "sherpa-onnx":
                self.assertEqual(
                    policy.package(family, [dict(tag_name="nightly"), data]),
                    (key, spec),
                )
            for invalid in [
                dict(draft=True),
                dict(prerelease=True),
                dict(tag_name="1.0.0-beta"),
                dict(assets=[asset, asset]),
                dict(assets=[dict(asset, digest=None)]),
                dict(assets=[dict(asset, size=0)]),
                dict(
                    assets=[dict(asset, browser_download_url="https://example.com/bad")]
                ),
            ]:
                with self.assertRaises(ValueError):
                    policy.package(family, {**data, **invalid}, version)
        self.assertTrue(policy.newer("Runtime-oMLX-0.10.0", "Runtime-oMLX-0.9.9"))

    def test_variant_selectors(self):
        for site in ("https://civitai.red", "https://civitai.com"):
            stem = site + "/api/download/models/11"
            params = "?type=Model&format=GGUF&size=full&fp=fp16"
            f = dict(id=45, downloadUrl=stem + params)
            suffix = server.civi_variant(f, 11)
            self.assertEqual(suffix, "&" + params[1:])
            self.assertTrue(server.CIVI_ROUTE.fullmatch(stem + "?fileId=45" + suffix))
            for invalid in [
                stem + params + "&token=x",
                stem + params + "&fileId=46",
                stem.replace("11", "12") + params,
                "https://other.invalid/" + params,
            ]:
                self.assertEqual(
                    server.civi_variant(dict(f, downloadUrl=invalid), 11), ""
                )

    def test_save_verified_updates(self):
        from io import BytesIO

        family = "Splash"
        base = server.ROOT / "Runtime-Splash-1.9.0"
        base.mkdir()
        (base / "existing").write_bytes(b"keep")
        spec = server.PACKAGES[base.name]
        target = server.ROOT / "Runtime-Splash-1.10.0"
        filename = spec["name"].replace("1.9.0", "1.10.0")
        asset = dict(
            name=filename,
            size=3,
            digest="sha256:" + server.hashlib.sha256(b"abc").hexdigest(),
            state="uploaded",
            browser_download_url=spec["url"].replace("1.9.0", "1.10.0"),
        )
        data = dict(draft=False, prerelease=False, tag_name="1.10.0", assets=[asset])
        binary = b"xyz"

        def upstream(url, official=False):
            self.assertTrue(official)
            if url == server.releases.api_url(family):
                return BytesIO(json.dumps(data).encode())
            self.assertEqual(url, asset["browser_download_url"])
            resp = BytesIO(binary)
            resp.getheader = lambda name, *args: (
                "3" if name == "Content-Length" else "application/octet-stream"
            )
            return resp

        with patch.object(server, "upstream", side_effect=upstream), server.LOCK:
            with patch.object(
                server,
                "check_space",
                side_effect=server.StorageError("Need more space"),
            ):
                with self.assertRaisesRegex(ValueError, "space"):
                    server.check_family(family, {})
            with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                server.check_family(family, {})
            self.assertFalse(target.exists())
            self.assertFalse(list(server.ROOT.glob(".localface-import-*")))
            binary = b"abc"
            self.assertIn("verified", server.check_family(family, {}))
            self.assertTrue(server.LOCK.locked())
            self.assertIn("Already saved", server.check_family(family, {}))
            self.assertEqual((base / "existing").read_bytes(), b"keep")
            (target / filename).write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Checksum"):
                server.check_family(family, {})
            self.assertEqual((target / filename).read_bytes(), b"bad")
            target.rename(server.ROOT / "Runtime-Splash-1.9.1")
            for n in range(2, 7):
                (server.ROOT / f"Runtime-Splash-1.9.{n}").mkdir()
            self.assertIn("verified", server.check_family(family, {}))

    def test_scoped_pairing(self):
        headers = {"X-Admin-Key": server.KEY}
        pair = "/api/runtime-pair"
        self.assertEqual(self.get(pair, {}, {"name": "Desk"})[0], 403)
        token = json.loads(self.get(pair, headers, {"name": "Desk"})[1])
        self.assertNotIn(token["token"], (server.ROOT / server.POLICY_FILE).read_text())
        self.assertNotIn(b"Desk", self.get("/api/updates")[1])
        auth = {"X-LocalFace-Runtime": token["token"]}
        self.assertEqual(self.get("/api/updates", auth, {"keep": 1})[0], 403)
        self.assertEqual(self.get("/api/updates", headers, {"keep": 0})[0], 400)
        self.assertEqual(self.get("/api/updates", headers, {"keep": 1})[0], 200)
        rid = "Runtime-Splash-1.9.0"
        result = dict(id=rid, sha=server.PACKAGES[rid]["sha"], mode="chat")
        body = dict(seq=1, results=[result])
        route = "/api/runtime-report"
        for change in (
            dict(seq=0),
            dict(results=[]),
            dict(results=[dict(result, sha="0" * 64)]),
            dict(prompt="never"),
            dict(results=[dict(result, model="never")]),
        ):
            self.assertEqual(self.get(route, auth, {**body, **change})[0], 400)
        self.assertEqual(self.get(route, headers, body)[0], 403)
        first = self.get(route, auth, body)
        self.assertEqual(first[0], 200)
        self.assertEqual(json.loads(first[1])["keep"], 1)
        self.assertEqual(first, self.get(route, auth, body))
        self.assertEqual(
            self.get(route, auth, dict(seq=1, results=[dict(result, mode="vision")]))[
                0
            ],
            400,
        )
        self.assertEqual(
            self.get("/api/runtime-revoke", headers, {"device": token["device"]})[0],
            200,
        )
        self.assertEqual(self.get(route, auth, body)[0], 403)

    def test_retention(self):
        def create(n, owned=True):
            rid = f"Runtime-Splash-2.0.{n}"
            name = f"splash-2.0.{n}-arm64-macos26.tar.gz"
            spec = dict(
                name=name, sha=server.hashlib.sha256(str(n).encode()).hexdigest()
            )
            folder = server.ROOT / rid
            folder.mkdir()
            (folder / name).write_text(str(n))
            server.save_meta(folder, dict(kind="runtime"))
            if owned:
                server.mark_download(folder, rid, spec)
            return dict(id=rid, sha=spec["sha"], mode="chat")

        rows = [create(i, i != 3) for i in range(10)]

        def rotate():
            return server.rotate("Splash", rows[-1]["id"])

        def folder(n):
            return server.ROOT / rows[n]["id"]

        server.save_meta(self.model, dict(runtimes=[rows[4]["id"]]))
        (folder(5) / "README.md").write_text("extra")
        (folder(6) / "splash-2.0.6-arm64-macos26.tar.gz").write_text("6")
        server.save_meta(folder(7), dict(kind="runtime", title="Custom"))
        self.assertEqual(rotate(), 0)
        a, b = [server.device_action("runtime-pair", {})["token"] for _ in range(2)]
        server.accept_report(a, dict(seq=1, results=rows[:3]))
        self.assertEqual(rotate(), 0)
        server.accept_report(b, dict(seq=1, results=[dict(rows[0], mode="vision")]))
        self.assertEqual(rotate(), 1)  # Only unreferenced update 8
        self.assertFalse(folder(8).exists())
        self.assertTrue(all(folder(i).exists() for i in (*range(8), 9)))
        self.get("/api/updates", {"X-Admin-Key": server.KEY}, {"keep": 1})
        self.assertEqual(rotate(), 1)
        self.assertFalse(folder(1).exists())
        self.assertTrue(folder(0).exists())
        self.assertTrue(folder(2).exists())
        self.assertTrue(folder(9).exists())
        server.accept_report(a, dict(seq=2, results=[rows[9]]))
        (server.ROOT / server.POLICY_FILE).write_text('{"keep":1}')
        with self.assertRaises(ValueError):
            rotate()
        self.assertTrue(folder(2).exists())

    def test_smb(self):
        (self.model / "partial.part").touch()
        (self.model / "link").symlink_to(self.model / "weights.gguf")
        self.assertEqual(len(json.loads(self.get("/api/models")[1])[0]["files"]), 1)
        nested = self.model / "nested"
        nested.mkdir()
        with (nested / "large sample.bin").open("wb") as file:
            file.truncate(5 * 1024**3)
        item = json.loads(self.get("/api/models?q=large")[1])[0]
        self.assertEqual(item["size"], 5 * 1024**3 + 10)
        self.assertEqual(
            self.get(item["files"][0]["url"], {"Range": "bytes=-2"}), (206, b"\x00\x00")
        )

    def test_dashboard(self):
        for path in ("/dashboard", "/dashboard.css", "/dashboard.js"):
            self.assertEqual(self.get(path)[0], 200)
        with patch.object(
            server, "upstream", side_effect=AssertionError("dashboard went online")
        ):
            code, body = self.get("/api/dashboard")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(data["scope"], "nas")
        self.assertEqual(data["rows"][0]["size"], 10)
        self.assertEqual(data["rows"][0]["files"], 1)
        self.assertGreater(data["disk"]["total"], 0)
        self.assertNotIn(server.KEY, body.decode())

    def test_favicon(self):
        html = self.get("/")[1]
        self.assertIn(b'rel="icon"', html)
        self.assertIn(b'href="/icon.png"', html)
        icon = Path("icon.png").read_bytes()
        for url in ("/icon.png", "/favicon.ico"):
            self.assertEqual(self.get(url), (200, icon))
            c = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
            try:
                c.request("HEAD", url)
                response = c.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), "image/png")
                self.assertEqual(response.getheader("Content-Length"), str(len(icon)))
                self.assertIn(
                    "default-src 'self'", response.getheader("Content-Security-Policy")
                )
                self.assertEqual(response.read(), b"")
            finally:
                c.close()

    def test_ranges(self):
        url = "/files/Sample/weights.gguf"
        self.assertEqual(self.get(url), (200, b"0123456789"))
        for r, expected in [("3-", b"3456789"), ("1-2", b"12"), ("-2", b"89")]:
            self.assertEqual(self.get(url, {"Range": "bytes=" + r}), (206, expected))
        self.assertEqual(self.get(url, {"Range": "bytes=11-"})[0], 416)

    def test_edit(self):
        edit = {"id": "Sample", "title": "Test", "description": "Example"}
        self.assertEqual(self.get("/api/edit", data=edit)[0], 403)
        header = {"X-Admin-Key": server.KEY}
        self.assertEqual(self.get("/api/edit", header, edit)[0], 200)
        self.assertEqual(server.catalog("example")[0]["title"], "Test")
        self.assertEqual(self.get("/api/import", header, edit)[0], 409)

    def test_origin_backfill_requires_current_nas_file_and_never_replaces(self):
        item = server.catalog("Sample")[0]
        self.assertEqual(item["originUrl"], "")
        link = "https://huggingface.co/example/weights"
        data = dict(id=item["id"], oid=item["files"][0]["oid"], originUrl=link)
        self.assertEqual(self.get("/api/origin", {}, data)[0], 403)
        _, header, _ = self.browser("login", {"key": server.KEY})
        cookie = header.split(";")[0]
        self.assertEqual(self.browser("origin", dict(data, oid="bad"), cookie)[0], 400)
        status, _, reply = self.browser("origin", data, cookie)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(reply)["changed"])
        self.assertEqual(server.read_card(self.model)["originUrl"], link)
        data["originUrl"] = "https://github.com/example/releases"
        status, _, reply = self.browser("origin", data, cookie)
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(reply)["changed"])
        self.assertEqual(server.catalog("example/weights")[0]["originUrl"], link)
        self.assertEqual(self.browser("edit", data, cookie)[0], 200)
        self.assertEqual(server.catalog("Sample")[0]["originUrl"], data["originUrl"])
        for url in ("javascript:alert(1)", "https://test@huggingface.co/o/r"):
            self.assertEqual(
                self.browser("edit", dict(data, originUrl=url), cookie)[0], 400
            )
        server.save_meta(self.model, dict(originUrl="javascript:alert(1)"))
        self.assertEqual(server.catalog("Sample")[0]["originUrl"], "")

    def test_uploaded_origin_is_informational(self):
        _, header, _ = self.browser("login", {"key": server.KEY})
        cookie = header.split(";")[0]
        manifest = dict(
            id="Uploaded",
            files=[dict(name="model.safetensors", size=3)],
            originUrl="https://huggingface.co/owner/repo",
            originRevision="1" * 40,
        )

        def upload():
            header = json.dumps(manifest).encode()
            body = f"{len(header):08d}".encode() + header + b"abc"
            return self.browser("upload", body, cookie)[0]

        manifest["originRevision"] = "not-a-commit"
        self.assertEqual(upload(), 400)
        manifest["originRevision"] = "1" * 40
        self.assertEqual(upload(), 201)
        item = server.catalog("Uploaded")[0]
        self.assertEqual(item["originUrl"], manifest["originUrl"])
        self.assertEqual(item["originRevision"], manifest["originRevision"])
        self.assertFalse(item["repo"])
        self.assertFalse(item["revision"])
        self.assertEqual(
            item["fileHashes"],
            {"model.safetensors": server.hashlib.sha256(b"abc").hexdigest()},
        )

    def test_checksum_progress_tied_to_current_file(self):
        path = self.model / "weights.gguf"
        oid = server.blob_id("Sample/weights.gguf", path.stat())
        with patch.dict(server.HASH_PROGRESS, {oid: 6}):
            endpoint = "/hash-progress/Sample/weights.gguf"
            code, body = self.get(endpoint)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body), {"done": 6, "total": 10})
            path.write_bytes(b"changed")
            self.assertEqual(json.loads(self.get(endpoint)[1]), {"done": 0, "total": 7})
            self.assertEqual(self.get("/hash-progress/../secret")[0], 404)

    def test_hash_index_survives_restart_and_rejects_replaced_files(self):
        path = self.model / "weights.gguf"
        endpoint = "/sha256/Sample/weights.gguf"
        digest = server.hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(server.catalog("Sample")[0]["fileHashes"], {})
        self.assertEqual(self.get(endpoint), (200, digest.encode()))
        server.checksum.cache_clear()
        original_open = Path.open
        reads = []

        def observe(file, *args, **kwargs):
            reads.append(file)
            return original_open(file, *args, **kwargs)

        with patch.object(Path, "open", observe):
            self.assertEqual(self.get(endpoint), (200, digest.encode()))
        self.assertNotIn(path, reads)
        item = server.catalog("Sample")[0]
        self.assertEqual(item["fileHashes"], {path.name: digest})
        self.assertNotIn("sha256", item["files"][0])
        self.assertEqual(self.get("/files/.localface-hashes")[0], 404)
        index = server.ROOT / ".localface-hashes"
        encoded = index.read_bytes()
        index.write_bytes(encoded.replace(digest.encode(), b"0" * 64))
        self.assertEqual(server.catalog("Sample")[0]["fileHashes"], {})
        index.write_bytes(encoded)
        stamp = path.stat().st_mtime_ns
        path.unlink()
        path.write_bytes(b"abcdefghij")
        os.utime(path, ns=(stamp, stamp))
        self.assertEqual(server.catalog("Sample")[0]["fileHashes"], {})
        new_hash = server.hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(self.get(endpoint), (200, new_hash.encode()))

    def test_download_direct_origin_and_checksum(self):
        with patch.object(server, "upstream") as request:
            response = request.return_value.__enter__.return_value
            response.getheader.side_effect = lambda k, *args: {
                "Content-Type": "application/octet-stream",
                "Content-Length": "3",
            }.get(k)
            response.read.side_effect = [b"abc", b""]
            self.assertTrue(server.LOCK.acquire(False))
            server.download(
                dict(
                    id="Example",
                    filename="file.bin",
                    url="https://huggingface.co/acme/proj/resolve/main/file.bin?token=omit",
                )
            )
        self.assertEqual(server.TASK["state"], "complete")
        meta = server.read_card(server.ROOT / "Example")
        self.assertEqual(meta["originUrl"], "https://huggingface.co/acme/proj")
        self.assertNotIn("token", json.dumps(meta))
        item = server.catalog("Example")[0]
        self.assertEqual(
            item["fileHashes"], {"file.bin": server.hashlib.sha256(b"abc").hexdigest()}
        )

    def test_import_mismatch(self):
        with patch.object(server, "upstream") as request:
            response = request.return_value.__enter__.return_value
            response.getheader.side_effect = lambda k, *args: {
                "Content-Type": "application/octet-stream",
                "Content-Length": "3",
            }.get(k)
            response.read.side_effect = [b"abc", b""]
            self.assertTrue(server.LOCK.acquire(False))
            server.download(
                dict(
                    id="Broken",
                    filename="file.bin",
                    url="https://example.org/file",
                    sha256="0" * 64,
                )
            )
            self.assertEqual(server.TASK["state"], "error")
            self.assertEqual(list(server.ROOT.iterdir()), [self.model])
            self.assertFalse(server.LOCK.locked())

    def test_links(self):
        for name in (
            "Qwen4-Demo-UD-Q4_K_M",
            "Qwen4-Demo-DFlash2",
            "Runtime-Splash-1.9.0",
            "STT-Whisper-Turbo",
            "TTS-Piper-en_US-lessac-high",
        ):
            folder = server.ROOT / name
            folder.mkdir()
            (folder / "weights.gguf").touch()
        model = server.catalog("Qwen4-Demo-UD")[0]
        self.assertEqual(model["draft"], "Qwen4-Demo-DFlash2")
        self.assertEqual(model["runtimes"], ["Runtime-Splash-1.9.0"])
        self.assertEqual(server.catalog("STT-Whisper")[0]["kind"], "stt")
        self.assertEqual(
            server.catalog("TTS-Piper")[0]["runtimes"], ["Runtime-sherpa-onnx-1.13.8"]
        )
        patch = {
            "id": "Sample",
            "title": "Test",
            "description": "",
            "kind": "language",
            "runtimes": ["Runtime-Splash-1.9.0"],
            "draft": "Qwen4-Demo-DFlash2",
        }
        self.assertEqual(
            self.get("/api/edit", {"X-Admin-Key": server.KEY}, patch)[0], 200
        )
        self.assertEqual(server.catalog("Sample")[0]["runtimes"], patch["runtimes"])
        self.assertEqual(self.get("/restore.sh?id=Sample&runtime=other")[0], 400)
        self.assertEqual(
            self.get("/api/guide?id=Sample&runtime=Runtime-Splash-1.9.0&draft=1")[0],
            200,
        )

    def test_offline_roundtrip(self):
        nested = self.model / "a folder"
        nested.mkdir()
        (nested / "it's a file.bin").write_bytes(b"abc")
        runtime = server.ROOT / "Runtime-Example"
        runtime.mkdir()
        (runtime / "run").write_bytes(b"test data")
        server.save_meta(self.model, dict(runtimes=[runtime.name]))
        code, script = self.get("/restore.sh?id=Sample&runtime=Runtime-Example")
        self.assertEqual(code, 200)
        self.assertNotIn(b"https://", script)
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / "LocalFace" / "Sample"
            folder.mkdir(parents=True)
            (folder / "weights.gguf.localface-part").write_bytes(b"0123")
            run = lambda: subprocess.run(
                ["bash"],
                input=script,
                env=dict(os.environ, HOME=home),
                capture_output=True,
                timeout=10,
            )
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((folder / "weights.gguf").read_bytes(), b"0123456789")
            self.assertEqual(
                (folder / "a folder" / "it's a file.bin").read_bytes(), b"abc"
            )
            self.assertEqual(
                (folder.parent / runtime.name / "run").read_bytes(), b"test data"
            )
            (folder / "weights.gguf").write_bytes(b"changed")
            self.assertNotEqual(run().returncode, 0)
            self.assertEqual((folder / "weights.gguf").read_bytes(), b"changed")

    def test_metadata_patch_and_clear(self):
        repo = "unsloth/Qwen4-35B-A3B-GGUF"
        server.save_meta(
            self.model, {"repo": repo, "runtimes": ["engine"], "custom": {"x": True}}
        )
        record = server.catalog("Unsloth")[0]
        self.assertIn("video", record["inputs"])
        self.assertEqual(record["producer"], "Qwen / Alibaba")
        self.assertEqual(record["license"], "Apache-2.0")
        patch = {
            "id": "Sample",
            "producer": "",
            "inputs": [],
            "outputs": ["Audio", "text"],
            "license": "Custom v2.1",
            "tags": ["Vision", "vision", "local"],
            "openness": "restricted",
        }
        header = {"X-Admin-Key": server.KEY}
        self.assertEqual(self.get("/api/edit", header, patch)[0], 200)
        self.assertEqual(
            self.get("/api/edit", header, dict(id="Sample", title="Test"))[0], 200
        )
        record = server.catalog("local custom")[0]
        self.assertEqual(record["inputs"], [])
        self.assertEqual(record["producer"], "")
        self.assertEqual(record["tags"], ["Vision", "local"])
        self.assertEqual(record["runtimes"], ["engine"])
        self.assertEqual(server.read_card(self.model)["custom"], {"x": True})
        self.assertEqual(
            len(
                json.loads(
                    self.get(
                        "/api/models?outputs=audio&tags=vision&tags=other&openness=restricted"
                    )[1]
                )
            ),
            1,
        )
        self.assertEqual(
            json.loads(self.get("/api/models?outputs=text&producer=Unknown")[1]), []
        )
        self.assertEqual(server.catalog("producer"), [])
        self.assertEqual(
            self.get("/api/edit", header, dict(id="Sample", inputs=["unknown mode"]))[
                0
            ],
            400,
        )
        self.assertEqual(
            self.get("/api/edit", header, dict(id="Sample", tags="abc"))[0], 400
        )

    def test_hub_suggestions(self):
        data = {
            "cardData": {"license": "other", "license_name": "Custom Research License"},
            "pipeline_tag": "image-text-to-text",
            "tags": ["vision", "base_model:example", 42],
        }
        meta = server.hub_info(data, "example/test")
        self.assertEqual(meta["inputs"], ["image", "text"])
        self.assertEqual(meta["license"], "Custom Research License")
        self.assertNotIn("openness", meta)
        self.assertNotIn("producer", meta)
        self.assertNotIn("base_model:example", meta["tags"])
        meta = server.hub_info(data, "unsloth/Inkling-2-Mini-GGUF")
        self.assertEqual(meta["license"], "Custom Research License")
        self.assertEqual(meta["openness"], "unknown")

    def test_studio_session_metadata(self):
        from io import BytesIO

        action = "studio-civitai"
        self.assertEqual(self.browser(action, {})[0], 401)
        _, header, _ = self.browser("login", {"key": server.KEY})
        cookie = header.split(";")[0]
        with (
            patch.object(
                server,
                "civi_key",
                side_effect=lambda site: (
                    "fixture" if site == server.CIVI_SITES[1] else ""
                ),
            ),
            patch.object(server, "upstream") as upstream,
        ):
            with patch.object(
                server.shutil, "disk_usage", return_value=SimpleNamespace(free=123456)
            ):
                caps = json.loads(self.browser(action, {}, cookie)[2])
            self.assertEqual(
                caps,
                dict(zip(server.CIVI_SITES, [False, True]))
                | dict(
                    workflowFiles=True,
                    generationData=True,
                    uploadHashes=True,
                    originLinks=True,
                    freeBytes=123456,
                    reserveBytes=server.RESERVE,
                ),
            )
            req = dict(site=server.CIVI_SITES[0], kind="version", id=23)
            self.assertEqual(self.browser(action, req, cookie)[0], 400)
            upstream.assert_not_called()
            req["site"] = server.CIVI_SITES[1]
            upstream.return_value = BytesIO(
                json.dumps(
                    dict(
                        id=23,
                        name="v1",
                        model=dict(type="LORA", name="Paint"),
                        files=[dict(id=4, downloadUrl="unused")],
                    )
                ).encode()
            )
            code, _, body = self.browser(action, req, cookie)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["name"], "v1")
            self.assertEqual(json.loads(body)["files"], [{"id": 4}])
            upstream.assert_called_with(
                req["site"] + "/api/v1/model-versions/23", account=True
            )
            upstream.return_value = BytesIO(
                b'{"items":[{"id":23,"type":"video","meta":{"steps":12}}]}'
            )
            code, _, body = self.browser(action, dict(req, kind="image"), cookie)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["items"][0]["meta"]["steps"], 12)

    def test_generation_data(self):
        from io import BytesIO

        route = "/api/studio-civitai"
        admin = {"X-Admin-Key": server.KEY}
        with (
            patch.object(server, "civi_key", return_value="fixture"),
            patch.object(server, "upstream") as request,
        ):
            for site in server.CIVI_SITES:
                req = dict(site=site, kind="generation", id=17)
                self.assertEqual(self.get(route, data=req)[0], 403)
                resources = [
                    dict(
                        imageId=17,
                        modelVersionId=22,
                        strength=0,
                        modelType="LORA",
                        unused=True,
                    ),
                    dict(imageId=18, modelVersionId=23),
                ]
                payload = dict(type="video", resources=resources, meta=dict(steps=12))
                request.return_value = BytesIO(
                    json.dumps(dict(result=dict(data=dict(json=payload)))).encode()
                )
                code, body = self.get(route, admin, req)
                self.assertEqual(code, 200)
                self.assertEqual(
                    json.loads(body),
                    dict(
                        status="ok",
                        type="video",
                        id=17,
                        resources=[
                            dict(modelVersionId=22, strength=0, modelType="LORA")
                        ],
                        meta=dict(steps=12),
                    ),
                )
                url = (
                    site
                    + "/api/trpc/image.getGenerationData?input=%7B%22json%22%3A%7B%22id%22%3A17%7D%7D"
                )
                request.assert_called_with(url, account=True)
                self.assertTrue(server.CIVI_ROUTE.fullmatch(url))
                self.assertFalse(server.CIVI_ROUTE.fullmatch(url + "&extra=1"))
                request.side_effect = ValueError(server.CIVI_ACCESS)
                self.assertEqual(
                    json.loads(self.get(route, admin, req)[1]), {"status": "denied"}
                )
                request.side_effect = None
                request.return_value = BytesIO(b"{}")
                self.assertEqual(
                    json.loads(self.get(route, admin, req)[1]),
                    {"status": "unavailable"},
                )

    def test_shared_lora_guides(self):
        site = "https://civitai.red"
        route = "/api/studio-civitai"
        req = dict(site=site, id=12, kind="guide")
        admin = {"X-Admin-Key": server.KEY}
        self.assertEqual(self.get(route, data=req)[0], 403)
        with (
            patch.object(server, "civi_key", return_value="fixture"),
            patch.object(
                server,
                "civi_api",
                side_effect=[
                    dict(
                        id=12,
                        modelId=14,
                        description="<p>Strength .6</p>",
                        trainedWords=["ink"],
                        images=[
                            dict(
                                type="image",
                                url="https://image.civitai.red/a?token=private",
                            )
                        ],
                        files=[dict(downloadUrl="private")],
                    ),
                    dict(id=14, name="Ink", type="LORA", description="Creator notes"),
                ],
            ) as fetch,
        ):
            first = json.loads(self.get(route, admin, req)[1])
            self.assertEqual(first["model"]["description"], "Creator notes")
            self.assertEqual(first["description"], "Strength .6")
            self.assertEqual(first["trainedWords"], ["ink"])
            server.save_meta(
                self.model,
                dict(civitai=dict(site=site, modelId=14, versionId=12, type="LORA")),
            )
            source = server.catalog("Creator notes")[0]["civitai"]
            self.assertEqual(source["versionNotes"], "Strength .6")
            self.assertEqual(source["trainedWords"], ["ink"])
            path = server.guide_path(site, 12)
            self.assertNotIn("private", path.read_text())
            self.assertEqual(json.loads(self.get(route, admin, req)[1]), first)
            self.assertEqual(fetch.call_count, 2)
            self.assertFalse(server.guide_path(server.CIVI, 12).exists())
            with patch.object(
                server.time, "time", return_value=path.stat().st_mtime + 90000
            ):
                fetch.side_effect = ValueError("offline")
                self.assertEqual(server.studio_guide(site, 12), first)
                self.assertEqual(fetch.call_count, 2)
                self.assertTrue(server.studio_guide(site, 12, refresh=True)["offline"])

    def test_checkpoint_details_prefetch_and_offline_inventory(self):
        site = "https://civitai.red"
        record = dict(site=site, modelId=14, versionId=81, type="Checkpoint",
                      name="Sky", description="<b>Original</b>", versionNotes="v2")
        server.save_meta(self.model, dict(civitai=record))
        with patch.object(server, "queue_guide") as queue:
            server.cache_folder(self.model)
            queue.assert_called_once_with(site, 81)
        self.assertEqual(server.catalog("")[0]["civitai"]["description"], "Original")
        path = server.guide_path(site, 81)
        path.parent.mkdir()
        path.write_text(json.dumps(server.guide_fields(
            dict(id=81, modelId=14, name="v2", description="Version notes",
                 images=[dict(type="video",url="https://image.civitai.red/sky.mp4")]),
            dict(name="Sky", type="Checkpoint", description="<p>Saved checkpoint guide</p>"),
        )))
        with patch.object(server, "civi_api", side_effect=AssertionError):
            source = server.catalog("Saved checkpoint guide")[0]["civitai"]
            self.assertEqual(source["versionNotes"], "Version notes")
            self.assertEqual(source["exampleCount"], 1)
            self.assertEqual(source["savedExamples"], 0)
            code, body = self.get("/api/studio-civitai", {"X-Admin-Key":server.KEY},
                                  dict(kind="gallery", site=site, id=81))
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["images"][0]["type"], "video")
            self.assertNotIn(b"sky.mp4", body)

    def test_guide_layout_and_private_gallery(self):
        site = server.CIVI
        request = dict(site=site, kind="gallery", id=19)
        headers = {"X-Admin-Key": server.KEY}
        url = "https://image.civitai.com/fixture.png"
        version = dict(
            id=19,
            modelId=4,
            name="v3",
            description="<p>Use <strong>ink</strong></p>",
            images=[dict(type="image", url=url)],
        )
        model = dict(
            id=4,
            creator=dict(username="Pat"),
            description='<h2>Notes</h2><ul><li onclick="bad()">One</li></ul><script>hidden</script><img src="bad">',
        )
        with (
            patch.object(server, "civi_key", return_value="fixture"),
            patch.object(server, "civi_api", side_effect=[version, model]) as fetch,
        ):
            code, body = self.get("/api/studio-civitai", headers, request)
            self.assertEqual(code, 200)
            result = json.loads(body)
            self.assertEqual(result["modelText"], "<h2>Notes</h2><ul><li>One</li></ul>")
            self.assertEqual(result["versionText"], version["description"])
            self.assertEqual(result["creator"], "Pat")
            self.assertNotIn(url, body.decode())
            self.assertEqual(
                result["images"][0]["token"],
                __import__("hashlib").sha256(url.encode()).hexdigest(),
            )
            self.assertEqual(self.get("/api/studio-civitai", data=request)[0], 403)
            with patch.object(server, "civi_key", return_value=""):
                self.assertEqual(
                    json.loads(self.get("/api/studio-civitai", headers, request)[1]),
                    result,
                )
            self.assertEqual(fetch.call_count, 2)

    def test_lora_notes_are_private_versioned_and_independent(self):
        headers = {"X-Admin-Key": server.KEY}
        url = "/api/lora-note"
        note = dict(key="version:25", revision="", text="ink 0.6\n光 <b>test</b>")
        self.assertEqual(self.get(url, data=note)[0], 403)
        saved = json.loads(self.get(url, headers, note)[1])
        self.assertTrue(saved["revision"])
        self.assertEqual(
            json.loads(self.get(url, headers, dict(key=note["key"]))[1]), saved
        )
        self.assertTrue(
            json.loads(self.get(url, headers, dict(note, text="stale"))[1])["conflict"]
        )
        self.assertNotIn("ink 0.6", json.dumps(server.catalog("")))
        self.assertEqual(server.lora_note(dict(key="version:26"))["text"], "")
        self.assertEqual(
            server.lora_note(dict(key="file:Folder/test.safetensors"))["text"], ""
        )
        self.assertEqual(
            server.lora_note(dict(note, revision=saved["revision"], text=""))["text"],
            "",
        )
        self.assertEqual(
            self.get(
                url, headers, dict(key="file:test", revision="", text="x" * 12001)
            )[0],
            400,
        )

    def test_example_cdn_redirect(self):
        from unittest.mock import Mock

        redirect = Mock(status=301)
        redirect.getheader.return_value = "https://blobs-b2.civitai.com/media/video.mp4"
        ready = Mock(status=200)
        with (
            patch.object(
                server.socket,
                "getaddrinfo",
                return_value=[(0, 0, 0, 0, ("1.1.1.1", 443))],
            ),
            patch.object(server.http.client, "HTTPSConnection") as conn,
        ):
            conn.return_value.getresponse.side_effect = [redirect, ready]
            self.assertIs(
                server.upstream(
                    "https://image.civitai.com/video.mp4", guide_media=True
                ),
                ready,
            )
            self.assertEqual(conn.call_args.args[0], "blobs-b2.civitai.com")
            for call in conn.return_value.request.call_args_list:
                self.assertNotIn("Authorization", call.kwargs["headers"])
            with self.assertRaises(ValueError):
                server.upstream(
                    "https://blobs-b2.civitai.com.invalid/a", guide_media=True
                )

    def test_guide_example_cache(self):
        from io import BytesIO

        site = "https://civitai.red"
        url = "https://image.civitai.red/fixture/width=300/test.png"
        video = "https://video.civitai.com/fixture/video.mp4"
        guide = server.guide_path(site, 12)
        guide.parent.mkdir()
        guide.write_text(
            json.dumps(
                dict(
                    id=12,
                    modelId=14,
                    model={},
                    images=[
                        dict(type="image", url=url),
                        dict(type="video", url=video),
                        dict(type="image", url=url + "?signed=secret"),
                        dict(type="image", url="https://other.invalid/demo.png"),
                    ],
                )
            )
        )
        route = "/api/studio-civitai"
        key = {"X-Admin-Key": server.KEY}
        digest = lambda value: server.hashlib.sha256(value.encode()).hexdigest()
        req = dict(kind="guide-example", site=site, id=12, example=digest(url))
        self.assertEqual(self.get(route, data=req)[0], 403)
        with patch.object(server, "civi_key", return_value=""):
            self.assertEqual(self.get(route, key, req)[0], 400)
        with (
            patch.object(server, "civi_key", return_value="fixture"),
            patch.object(server, "upstream") as fetch,
        ):
            for bad in [
                None,
                "../foo",
                url,
                digest(url + "?signed=secret"),
                digest("https://other.invalid/demo.png"),
                digest(url).upper(),
            ]:
                self.assertEqual(self.get(route, key, dict(req, example=bad))[0], 400)
            fetch.assert_not_called()
            for source, body, mime in [
                (url, b"\x89PNG\r\n\x1a\nexample", "image/png"),
                (video, b"\0\0\0\x18ftypisom", "video/mp4"),
            ]:
                data = dict(req, example=digest(source))
                cache = guide.parent / (data["example"] + ".media")
                stream = BytesIO(body)
                stream.getheader = lambda header: str(len(body))
                fetch.return_value = stream
                self.assertEqual(self.get(route, key, data), (200, body))
                fetch.assert_called_once_with(source, guide_media=True)
                self.assertEqual(cache.read_bytes(), body)
                self.assertEqual(cache.stat().st_mode & 0o077, 0)
                fetch.reset_mock()
                self.assertEqual(
                    server.studio_guide_example(site, 12, digest(source)), (body, mime)
                )
                self.assertEqual(self.get(route, key, dict(data, id=11))[0], 400)
                self.assertEqual(
                    self.get(route, key, dict(data, site=server.CIVI))[0], 400
                )
                fetch.assert_not_called()
                cache.unlink()
                cache.symlink_to(guide)
                self.assertEqual(self.get(route, key, data)[0], 400)
                fetch.assert_not_called()
                cache.unlink()
                for bad, length in [
                    (b"<html>", 6),
                    (body, len(body) + 1),
                    (body, (48 if source == video else 16) * 1024**2 + 1),
                ]:
                    stream = BytesIO(bad)
                    stream.getheader = lambda header: str(length)
                    fetch.return_value = stream
                    self.assertEqual(self.get(route, key, data)[0], 400)
                    self.assertFalse(cache.exists())
                fetch.reset_mock()
        with self.assertRaises(ValueError):
            server.upstream(url + "?signed=secret", guide_media=True)

    def test_studio_civitai(self):
        from io import BytesIO

        route = "/api/studio-civitai"
        admin = {"X-Admin-Key": server.KEY}
        self.assertEqual(self.get(route, data={})[0], 403)
        with (
            patch.object(server, "civi_key", return_value="fixture"),
            patch.object(server, "upstream") as upstream,
        ):
            with patch.object(server.shutil, "disk_usage", side_effect=OSError):
                caps = json.loads(self.get(route, admin, {})[1])
            self.assertEqual(
                caps,
                {site: True for site in server.CIVI_SITES}
                | dict(
                    workflowFiles=True,
                    generationData=True,
                    uploadHashes=True,
                    originLinks=True,
                    freeBytes=None,
                    reserveBytes=server.RESERVE,
                ),
            )
            for site in server.CIVI_SITES:
                req = dict(site=site, kind="image", id=7)
                upstream.return_value = BytesIO(
                    json.dumps(
                        dict(
                            items=[
                                dict(
                                    id=7,
                                    type="video",
                                    browsingLevel=2,
                                    meta=dict(prompt="lake"),
                                ),
                                dict(id=8),
                                dict(id=7, type="audio"),
                            ]
                        )
                    ).encode()
                )
                result = json.loads(self.get(route, admin, req)[1])
                self.assertEqual(len(result["items"]), 1)
                url = site + "/api/v1/images?imageId=7&withMeta=true&nsfw=X"
                self.assertTrue(server.CIVI_ROUTE.fullmatch(url))
                upstream.assert_called_with(url, account=True)
                payload = b"fixture"
                sha = server.hashlib.sha256(payload).hexdigest()
                model = dict(
                    id=7,
                    files=[
                        dict(
                            id=23,
                            type="Model" if site == server.CIVI else "Diffusion Model",
                            name="a.safetensors",
                            virusScanResult="Success",
                            pickleScanResult="Success",
                            hashes=dict(SHA256=sha),
                            sizeKB=len(payload) / 1024,
                        )
                    ],
                )
                stream = BytesIO(payload)
                stream.getheader = lambda name, default: default
                upstream.side_effect = [BytesIO(json.dumps(model).encode()), stream]
                self.assertEqual(
                    self.get(route, admin, dict(req, kind="file", fileId=23, sha=sha)),
                    (200, payload),
                )
                upstream.assert_called_with(
                    site + "/api/download/models/7?fileId=23", account=True
                )
                upstream.side_effect = None
            self.assertEqual(
                self.get(route, admin, dict(req, site="https://invalid.example"))[0],
                400,
            )

    def test_studio_weight_formats_and_errors(self):
        from io import BytesIO

        route = "/api/studio-civitai"
        admin = {"X-Admin-Key": server.KEY}
        payload = b"GGUF" + bytes(8)
        sha = server.hashlib.sha256(payload).hexdigest()
        with (
            patch.object(server, "civi_key", return_value="fixture"),
            patch.object(server, "upstream") as upstream,
        ):
            for site in server.CIVI_SITES:
                req = dict(site=site, kind="file", id=7, fileId=23, sha=sha)
                file = dict(
                    id=23,
                    type="Diffusion Model",
                    hashes=dict(SHA256=sha),
                    sizeKB=len(payload) / 1024,
                    virusScanResult="Success",
                    pickleScanResult="Success",
                )

                def metadata(**changes):
                    return BytesIO(
                        json.dumps(dict(id=7, files=[dict(file, **changes)])).encode()
                    )

                for ext in ("GGUF", "sft", "ckpt", "pt", "pth", "bin"):
                    stream = BytesIO(payload)
                    stream.getheader = lambda name, default: default
                    upstream.side_effect = [metadata(name="video." + ext), stream]
                    self.assertEqual(self.get(route, admin, req), (200, payload))
                    upstream.assert_called_with(
                        site + "/api/download/models/7?fileId=23", account=True
                    )
                file["name"] = "video.gguf"
                for change in (
                    dict(name="file.exe"),
                    dict(virusScanResult="Pending"),
                    dict(pickleScanResult="Danger"),
                    dict(hashes={}),
                    dict(id=22),
                ):
                    upstream.side_effect = [metadata(**change)]
                    self.assertEqual(self.get(route, admin, req)[0], 400)
                for code in (403, 429):
                    upstream.side_effect = [
                        metadata(),
                        server.CivitaiHTTPError(code, "Denied"),
                    ]
                    status, body = self.get(route, admin, req)
                    self.assertEqual(status, 502)
                    self.assertEqual(json.loads(body)["upstreamStatus"], code)
                    self.assertEqual(json.loads(body)["upstreamSource"], "Civitai")

    def test_studio_workflow_files(self):
        from io import BytesIO
        from zipfile import ZipFile

        route = "/api/studio-civitai"
        admin = {"X-Admin-Key": server.KEY}
        site = server.CIVI_SITES[0]
        graph = b'{"nodes":[]}'
        archive = BytesIO()
        with ZipFile(archive, "w") as out:
            out.writestr("workflow.json", graph)
        with (
            patch.object(server, "civi_key", return_value="fixture"),
            patch.object(server, "civi_api") as metadata,
            patch.object(server, "upstream") as upstream,
        ):
            for payload, name, model_kind, kind in [
                (graph, "graph.JSON", "Checkpoint", "Workflow"),
                (archive.getvalue(), "graph.zip", "Workflow", "Model"),
            ]:
                sha = server.hashlib.sha256(payload).hexdigest()
                req = dict(site=site, kind="workflow", id=7, fileId=23, sha=sha)
                file = dict(
                    id=23,
                    type=kind,
                    name=name,
                    sizeKB=len(payload) / 1024,
                    virusScanResult="Success",
                    hashes=dict(SHA256=sha.upper()),
                )
                version = dict(id=7, model=dict(type=model_kind), files=[file])
                metadata.return_value = version
                upstream.return_value = BytesIO(payload)
                self.assertEqual(self.get(route, data=req)[0], 403)
                self.assertEqual(self.get(route, admin, req), (200, payload))
                metadata.assert_called_with("model-versions/7", site)
                upstream.assert_called_with(
                    site + "/api/download/models/7?fileId=23", account=True
                )
            upstream.reset_mock()
            for changes in [
                dict(name="model.safetensors"),
                dict(sizeKB=5121),
                dict(sizeKB=0),
                dict(virusScanResult="Pending"),
                dict(hashes={}),
                dict(id=24),
            ]:
                metadata.return_value = dict(version, files=[dict(file, **changes)])
                self.assertEqual(self.get(route, admin, req)[0], 400)
            metadata.return_value = dict(version, model=dict(type="Checkpoint"))
            self.assertEqual(self.get(route, admin, req)[0], 400)
            metadata.return_value = version
            for changes in [
                dict(sha=sha.upper()),
                dict(sha="0" * 64),
                dict(fileId=True),
            ]:
                self.assertEqual(self.get(route, admin, dict(req, **changes))[0], 400)
            upstream.assert_not_called()
            for invalid in [b"bad zip", b"0" * (5 * 1024**2 + 1)]:
                bad_sha = server.hashlib.sha256(invalid).hexdigest()
                file["hashes"]["SHA256"] = bad_sha
                upstream.return_value = BytesIO(invalid)
                self.assertEqual(self.get(route, admin, dict(req, sha=bad_sha))[0], 400)
            file["hashes"]["SHA256"] = sha
            upstream.return_value = BytesIO(payload + b"changed")
            self.assertEqual(self.get(route, admin, req)[0], 400)

    def test_civi_key_scope(self):
        resolve = server.socket.getaddrinfo

        def addresses(host, *args, **kwargs):
            if host == "127.0.0.1":
                return resolve(host, *args, **kwargs)
            return [(0, 0, 0, "", ("1.1.1.1", 443))]

        admin = {"X-Admin-Key": server.KEY}
        with (
            tempfile.TemporaryDirectory() as work,
            patch.object(server, "CIVI_DIR", Path(work)),
            patch.object(
                server.socket,
                "getaddrinfo",
                side_effect=addresses,
            ),
            patch.object(server.http.client, "HTTPSConnection") as https,
        ):
            com = Path(work) / ".civitai.com.key"
            red = Path(work) / ".civitai.red.key"
            token = secrets.token_urlsafe(24)
            com.write_text(token)
            com.chmod(0o400)
            red.symlink_to(com)
            self.assertEqual(self.get("/api/civitai", data={})[0], 403)
            status, payload = self.get("/api/civitai", admin, {})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(payload), dict(com=True, red=False))
            self.assertEqual(
                self.get("/api/civitai", admin, dict(key="example"))[0], 400
            )
            red.unlink()
            red.write_text("invalid" + chr(10) + "header")
            red.chmod(0o400)
            self.assertEqual(server.civi_key("https://civitai.red"), "")
            red.chmod(0o600)
            red.write_text(secrets.token_urlsafe(24))
            self.assertEqual(server.civi_key("https://civitai.red"), "")
            red.chmod(0o400)
            request = https.return_value.request
            reply = https.return_value.getresponse.return_value
            reply.status = 200
            path = "/api/download/models/1?fileId=3"
            server.upstream(server.CIVI + path)
            self.assertNotIn("Authorization", request.call_args.kwargs["headers"])
            for url in [
                "https://example.org" + path,
                "https://www.civitai.com" + path,
                server.CIVI + path + "&token=example",
                server.CIVI + "/api/v1/account",
            ]:
                with self.assertRaises(ValueError):
                    server.upstream(url, account=True)
            self.assertEqual(request.call_count, 1)
            for site, secret in [
                (server.CIVI, token),
                ("https://civitai.red", red.read_text()),
            ]:
                for url in [
                    site + path,
                    site + "/api/v1/models/7",
                    site + "/api/v1/model-versions/8",
                ]:
                    request.reset_mock()
                    from unittest.mock import Mock

                    first = Mock(status=302)
                    second = Mock(status=307)
                    first.getheader.return_value = site + path
                    second.getheader.return_value = "https://cdn.example.org/file"
                    https.return_value.getresponse.side_effect = [first, second, reply]
                    server.upstream(url, account=True)
                    calls = request.call_args_list
                    self.assertEqual(len(calls), 3)
                    self.assertEqual(
                        calls[0].kwargs["headers"]["Authorization"], "Bearer " + secret
                    )
                    for redirected in calls[1:]:
                        self.assertNotIn("Authorization", redirected.kwargs["headers"])
                    self.assertNotIn(secret, calls[0].args[1])
            https.return_value.getresponse.side_effect = None
            com.unlink()
            server.upstream(server.CIVI + path, account=True)
            self.assertNotIn("Authorization", request.call_args.kwargs["headers"])
            self.assertEqual(
                json.loads(self.get("/api/civitai", admin, {})[1]),
                dict(com=False, red=True),
            )

    def test_civi_red_site(self):
        import hashlib

        base = "https://civitai.red"
        page = "https://www.civitai.red/models/22/name?modelVersionId=44"
        self.assertEqual(
            server.civi_reference(page), base + "/models/22?modelVersionId=44"
        )
        model = dict(
            id=22,
            name="Sample",
            availability="Public",
            type="Checkpoint",
            modelVersions=[dict(id=44, availability="Public")],
        )
        version = dict(
            id=44,
            modelId=22,
            status="Published",
            files=[
                dict(
                    type="Model",
                    id=5,
                    name="model.safetensors",
                    sizeKB=3 / 1024,
                    hashes=dict(SHA256=hashlib.sha256(b"abc").hexdigest()),
                )
            ],
        )
        with patch.object(server, "upstream") as request:
            response = request.return_value.__enter__.return_value
            response.read.side_effect = [json.dumps(version), json.dumps(model)] * 2 + [
                b"abc",
                b"",
            ]
            response.getheader.side_effect = lambda k, *args: (
                "3" if k == "Content-Length" else "application/octet-stream"
            )
            info = server.civi_lookup(page)
            self.assertEqual(info["civitai"]["site"], base)
            self.assertTrue(server.LOCK.acquire(False))
            server.download(
                dict(id="Red", civitai=page, revision=info["revision"], fileId=5)
            )
            self.assertEqual(server.TASK["state"], "complete")
            for call in request.call_args_list:
                self.assertTrue(call.args[0].startswith(base + "/api/"))
                self.assertTrue(call.kwargs["account"])
            self.assertEqual(
                server.catalog("civitai.red")[0]["civitai"]["url"],
                server.civi_reference(page),
            )
            self.assertEqual(
                self.get(
                    "/api/import",
                    {"X-Admin-Key": server.KEY},
                    dict(
                        id="Other", url=base + "/api/download/models/44", filename="foo"
                    ),
                )[0],
                400,
            )

    def test_civi_filters(self):
        for raw in [
            "https://civitai.com/models/3?token=sample",
            "https://user@civitai.com/models/3",
            "http://civitai.com/models/1",
            "https://example.org/models/2",
            "https://civitai.com/models/1?fileId=3&fileId=4",
            "https://civitai.com/models/1?modelVersionId=0",
        ]:
            with self.assertRaises(ValueError):
                server.civi_source(raw)
        header = {"X-Admin-Key": server.KEY}
        self.assertEqual(
            self.get("/api/preview", data={"civitai": server.CIVI + "/models/1"})[0],
            403,
        )
        self.assertEqual(
            self.get(
                "/api/import",
                header,
                dict(
                    id="Test",
                    url=server.CIVI + "/api/download/models/4",
                    filename="test.bin",
                ),
            )[0],
            400,
        )
        with patch.object(
            server, "upstream", side_effect=ValueError(server.CIVI_ACCESS)
        ):
            status, body = self.get(
                "/api/preview", header, dict(civitai=server.CIVI + "/models/1")
            )
            self.assertEqual(status, 400)
            self.assertIn(b"public download access", body)

    def test_civitai(self):
        import hashlib

        version = dict(
            id=42,
            modelId=1,
            status="Published",
            name="One",
            trainedWords=["summer sky"],
            baseModel="Wan 2.2",
            files=[],
        )
        for i, size in ((20, "full"), (21, "pruned")):
            version["files"].append(
                dict(
                    id=i,
                    type="Model",
                    name=f"model-{i}.safetensors",
                    metadata=dict(format="SafeTensor", size=size, fp="fp16"),
                    sizeKB=3 / 1024,
                    hashes={"SHA256": hashlib.sha256(b"abc").hexdigest().upper()},
                    downloadUrl="https://example.org/untrusted",
                )
            )
        model = dict(
            id=1,
            type="Checkpoint",
            name="Sky",
            availability="Public",
            tags=["landscape"],
            creator=dict(username="Artist"),
            allowDerivatives=False,
            modelVersions=[dict(id=42, availability="Public")],
            description="<h1>untrusted</h1>",
        )

        def metadata(endpoint, site):
            self.assertEqual(site, server.CIVI)
            self.assertIn(endpoint, ["model-versions/42", "models/1"])
            return model if endpoint == "models/1" else version

        page = server.CIVI + "/models/1/sky?modelVersionId=42"
        with (
            patch.object(server, "civi_api", side_effect=metadata),
            patch.object(server, "upstream") as request,
        ):
            self.assertEqual(len(server.civi_lookup(page)["files"]), 2)
            result = server.civi_lookup(
                server.CIVI
                + "/api/download/models/42?type=Model&format=SafeTensor&size=pruned&fp=fp16"
            )
            self.assertEqual(result["kind"], "video")
            self.assertEqual([f["id"] for f in result["files"]], [21])
            self.assertEqual(result["files"][0]["size"], 3)
            self.assertEqual(result["civitai"]["description"], "untrusted")
            self.assertNotIn("<h1>", json.dumps(result))
            self.assertNotIn("https://example.org/untrusted", json.dumps(result))
            with self.assertRaisesRegex(ValueError, "matching"):
                server.civi_lookup(page + "&fileId=9")
            with patch.dict(version, paidAccess=True):
                with self.assertRaisesRegex(ValueError, "public"):
                    server.civi_lookup(page)
            with patch.dict(model, modelVersions=[dict(id=3, availability="Public")]):
                with self.assertRaisesRegex(ValueError, "version"):
                    server.civi_lookup(page)
            model["type"] = "LORA"
            page += "&fileId=21"
            info = server.civi_lookup(page)
            self.assertEqual(info["kind"], "adapter")
            self.assertEqual(info["civitai"]["description"], "untrusted")
            data = dict(id="New", civitai=page, revision=info["revision"], fileId=21)
            with patch.dict(version, trainedWords=["new"]):
                self.assertTrue(server.LOCK.acquire(False))
                server.download(data)
                self.assertIn("changed", server.TASK["message"])
            self.assertTrue(server.LOCK.acquire(False))
            server.download(dict(data, fileId=20))
            self.assertEqual(server.TASK["state"], "error")
            request.assert_not_called()
            response = request.return_value.__enter__.return_value
            response.getheader.side_effect = lambda k, *args: {
                "Content-Type": "application/octet-stream",
                "Content-Length": "3",
            }.get(k)
            response.read.side_effect = [b"bad", b"", b"abc", b""]
            self.assertTrue(server.LOCK.acquire(False))
            server.download(data)
            self.assertIn("Checksum", server.TASK["message"])
            self.assertIn("model-21.safetensors", server.TASK["message"])
            self.assertIn("received", server.TASK["message"])
            self.assertEqual(list(server.ROOT.iterdir()), [self.model])
            self.assertTrue(server.LOCK.acquire(False))
            server.download(data)
            request.assert_called_with(
                server.CIVI + "/api/download/models/42?fileId=21", account=True
            )
            self.assertEqual(server.TASK["state"], "complete")
            self.get(
                "/api/edit", {"X-Admin-Key": server.KEY}, dict(id="New", title="Edited")
            )
            item = server.catalog("summer sky artist")[0]
            self.assertEqual(item["kind"], "adapter")
            self.assertEqual(item["civitai"]["fileId"], 21)
            self.assertFalse(item["civitai"]["allowDerivatives"])
            self.assertEqual(
                item["civitai"]["url"], server.CIVI + "/models/1?modelVersionId=42"
            )
            self.assertEqual(item["license"], "")
            self.assertIn("landscape", item["tags"])
            self.assertTrue(item["hub"]["id"].startswith("localface/"))

    def test_catalog_adapter_discovery(self):
        for folder, files in (
            ("LoRAs", ["cinematic.safetensors"]),
            ("Brushes", ["blue-lora.safetensors", "README.md"]),
            ("Studio", ["adapter_model.safetensors", "adapter_config.json"]),
            ("Mixed", ["model.safetensors", "detail_lora.safetensors"]),
            ("Floral", ["floral.safetensors"]),
        ):
            root = server.ROOT / folder
            root.mkdir()
            for filename in files:
                (root / filename).write_bytes(b"fixture")
        self.assertEqual(
            {item["id"] for item in server.catalog("adapters")},
            {"LoRAs", "Brushes", "Studio"},
        )
        self.assertEqual(server.catalog("blue_lora")[0]["id"], "Brushes")
        server.save_meta(server.ROOT / "Brushes", dict(kind="image"))
        self.assertEqual(server.catalog("blue-lora")[0]["kind"], "image")

    def test_studio_upload_checksum(self):
        import hashlib

        _, header, _ = self.browser("login", {"key": server.KEY})
        cookie = header.split(";")[0]
        files = [
            dict(
                name="detail.safetensors",
                size=3,
                sha256=hashlib.sha256(b"abc").hexdigest(),
            ),
            dict(name="notes.txt", size=2, sha256=hashlib.sha256(b"de").hexdigest()),
        ]

        def send(body):
            frame = json.dumps(
                dict(
                    id="Studio-123",
                    title="Detail Brush",
                    kind="adapter",
                    civiSource="https://civitai.red/models/7?modelVersionId=22",
                    files=files,
                )
            ).encode()
            return self.browser(
                "upload", f"{len(frame):08d}".encode() + frame + body, cookie
            )[0]

        for body in (b"axcde", b"abcdx"):
            self.assertEqual(send(body), 400)
            self.assertFalse((server.ROOT / "Studio-123").exists())
            self.assertFalse(list(server.ROOT.glob(".localface-import-*")))
        self.assertEqual(send(b"abcde"), 201)
        item = server.catalog("Detail-Brush")[0]
        self.assertEqual(item["kind"], "adapter")
        self.assertEqual(item["title"], "Detail Brush")
        self.assertEqual(item["originUrl"], item["civiSource"])
        self.assertEqual(
            item["civiSource"], "https://civitai.red/models/7?modelVersionId=22"
        )

    def test_civi_device_upload(self):
        import hashlib

        _, header, _ = self.browser("login", {"key": server.KEY})
        cookie = header.split(";")[0]
        page = server.CIVI + "/models/7/name?modelVersionId=22"
        model = dict(
            id=7,
            availability="Public",
            type="LORA",
            name="Trail",
            tags=["sky"],
            modelVersions=[dict(id=22, availability="Public")],
        )
        digest = hashlib.sha256(b"abc").hexdigest()
        version = dict(
            id=22,
            modelId=7,
            status="Published",
            paidAccess=True,
            trainedWords=["sky blue"],
            baseModel="SDXL",
            files=[
                dict(
                    id=55,
                    name="original.safetensors",
                    sizeKB=3 / 1024,
                    type="Model",
                    hashes={"SHA256": digest},
                )
            ],
        )

        def metadata(path, site):
            self.assertEqual(site, server.CIVI)
            return {"models/7": model, "model-versions/22": version}[path]

        def send(values, blob=b"abc"):
            frame = json.dumps(
                dict(files=[dict(name="renamed.bin", size=len(blob))], **values)
            ).encode()
            return self.browser(
                "upload", f"{len(frame):08d}".encode() + frame + blob, cookie
            )[0]

        with (
            patch.object(server, "upstream") as request,
            patch.object(server, "civi_api", side_effect=metadata) as api,
        ):
            status, body = self.get(
                "/api/preview", {"X-Admin-Key": server.KEY}, dict(civitai=page)
            )
            self.assertEqual(status, 200)
            result = json.loads(body)
            self.assertTrue(result["uploadOnly"])
            opts = dict(
                id="Found",
                civitai=page,
                fileId=55,
                revision=result["revision"],
                producer="Example",
                runtimes=["Tool"],
            )
            self.assertTrue(server.LOCK.acquire(False))
            server.download(opts)
            self.assertEqual(server.TASK["state"], "error")
            self.assertEqual(server.TASK["fileId"], 55)
            self.assertEqual(
                server.TASK["civiRetry"], server.CIVI + "/models/7?modelVersionId=22"
            )
            for changes in (
                dict(revision="0" * 64),
                dict(fileId=54),
                dict(civiSource=page),
                dict(civitai=result["civitai"]),
            ):
                self.assertEqual(send({**opts, **changes}), 400)
            self.assertEqual(send(opts, b"ab"), 400)
            self.assertEqual(send(opts, b"abd"), 400)
            self.assertEqual(
                set(server.ROOT.iterdir()),
                {self.model, server.ROOT / ".localface-sessions"},
            )
            self.assertEqual(send(opts), 201)
            item = server.catalog("sky blue")[0]
            self.assertEqual(item["files"][0]["name"], "original.safetensors")
            self.assertEqual(item["civitai"]["sha256"], digest)
            self.assertEqual(item["kind"], "adapter")
            self.assertEqual(item["producer"], "Example")
            self.assertEqual(item["runtimes"], ["Tool"])
            self.assertIn("sky", item["tags"])
            api.reset_mock()
            note = dict(id="Manual", kind="image", tags=["paint"], civiSource=page)
            for unsafe in (
                page + "&token=secret",
                "https://example.org/models/7",
                {"url": page},
            ):
                self.assertEqual(send(dict(note, civiSource=unsafe)), 400)
            self.assertEqual(send(note), 201)
            self.get(
                "/api/edit",
                {"X-Admin-Key": server.KEY},
                dict(id="Manual", title="New title"),
            )
            item = server.catalog("paint")[0]
            self.assertEqual(
                item["civiSource"], server.CIVI + "/models/7?modelVersionId=22"
            )
            self.assertNotIn("civitai", item)
            self.assertEqual(item["kind"], "image")
            api.assert_not_called()
            request.assert_not_called()

    def test_generation_models(self):
        for task, kind in server.MEDIA_TASKS.items():
            meta = server.hub_info(
                {"pipeline_tag": task, "library_name": "diffusers"}, "example/demo"
            )
            self.assertEqual(meta["inputs"], [task.split("-")[0]])
            self.assertEqual(meta["outputs"], [kind])
            self.assertEqual(server.generation_kind(meta["tags"]), kind)
            self.assertIn("diffusers", meta["tags"])
        self.assertIsNone(
            server.generation_kind(["image-text-to-text", "text-to-image"])
        )
        self.assertEqual(server.generation_kind(["text-to-image", "LoRA"]), "adapter")
        runtime_id = "Runtime-ComfyUI-1.4.0"
        package = server.PACKAGES[runtime_id]
        folder = server.ROOT / runtime_id
        folder.mkdir()
        with (folder / package["name"]).open("wb") as file:
            file.truncate(package["size"])
        runtime = server.catalog("ComfyUI")[0]
        self.assertTrue(runtime["originUrl"].startswith("https://github.com/"))
        self.assertIn("video generation", runtime["tags"])
        self.assertEqual(runtime["outputs"], ["image", "video"])
        server.save_meta(
            self.model, dict(kind="video", tags=["image-to-video", "custom"])
        )
        model = server.catalog("custom generation")[0]
        self.assertEqual(model["inputs"], ["image"])
        self.assertEqual(model["outputs"], ["video"])
        self.assertEqual(model["runtimes"], [runtime_id])
        self.assertEqual(server.hub_card(model)["pipeline_tag"], "image-to-video")
        self.assertIn("requires internet", server.recipe(model, runtime, None))
        self.assertNotIn("tar -xf", server.recipe(runtime, None, None))
        server.save_meta(self.model, dict(kind="adapter", tags=["LoRA"], inputs=[]))
        adapter = server.catalog("LoRA")[0]
        self.assertEqual(adapter["runtimes"], [])
        self.assertIn("base model", server.recipe(adapter, None, None))

    def test_import_metadata(self):
        source = {
            "revision": "demo",
            "files": [{"name": "test.bin", "size": 3}],
            "metadata": {"license": "MIT", "inputs": ["image"], "tags": ["tag"]},
        }
        with (
            patch.object(server, "lookup", return_value=source),
            patch.object(server, "upstream") as request,
        ):
            response = request.return_value.__enter__.return_value
            response.getheader.side_effect = lambda k, *args: {
                "Content-Type": "application/octet-stream",
                "Content-Length": "3",
            }.get(k)
            response.read.side_effect = [b"abc", b""]
            self.assertTrue(server.LOCK.acquire(False))
            server.download(
                dict(
                    id="Imported",
                    repo="example/demo",
                    revision="demo",
                    files=["test.bin"],
                    tags=[],
                    producer="Creator",
                )
            )
        result = server.catalog("Imported")[0]
        self.assertEqual(result["tags"], [])
        self.assertEqual(result["inputs"], ["image"])
        self.assertEqual(result["license"], "MIT")
        self.assertEqual(result["openness"], "unknown")
        self.assertEqual(result["producer"], "Creator")
        self.assertEqual(result["originUrl"], "https://huggingface.co/example/demo")

    def test_hub(self):
        server.save_meta(
            self.model, dict(repo="acme/Demo", revision="upstream-only", title="Test")
        )
        runtime = server.ROOT / "Runtime-Tool"
        runtime.mkdir()
        (runtime / "exe").touch()
        child = self.model / "a folder" / "nested"
        child.mkdir(parents=True)
        (child / "file.txt").write_text("contents")
        (child / "tmp.part").touch()
        api = "/hf/api/models"
        original = json.loads(self.get("/api/models")[1])
        self.assertNotIn("hub", next(m for m in original if m["kind"] == "runtime"))
        hub = next(m["hub"] for m in original if m["kind"] == "language")
        models = json.loads(self.get(api)[1])
        self.assertEqual([m["id"] for m in models], ["acme/Demo"])
        self.assertEqual(models[0]["sha"], hub["sha"])
        self.assertEqual(len(models[0]["siblings"]), 2)
        repo = api + "/" + hub["localId"]
        self.assertEqual(
            json.loads(self.get(repo + "/refs")[1])["branches"],
            [{"name": "main", "ref": "refs/heads/main", "targetCommit": hub["sha"]}],
        )
        tree = json.loads(self.get(repo + "/tree/main?recursive=true")[1])
        self.assertEqual(len(tree), 4)
        self.assertTrue(all(len(item["oid"]) == 40 for item in tree))
        self.assertEqual(
            len(json.loads(self.get(repo + "/tree/main/a%20folder%2Fnested")[1])), 1
        )
        self.assertEqual(self.get(repo + "/revision/upstream-only")[0], 404)
        self.assertEqual(self.get(repo + "/revision/" + hub["sha"])[0], 200)
        file = "/hf/" + hub["localId"] + "/resolve/main/"
        self.assertEqual(
            self.get(file + "a%20folder/nested/file.txt"), (200, b"contents")
        )
        self.assertEqual(self.get(file + ".localface.json")[0], 404)
        self.assertEqual(
            self.get(file + "weights.gguf", {"Range": "bytes=2-4"}), (206, b"234")
        )
        conn = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
        try:
            for suffix, status, code in (
                ("weights.gguf", 200, None),
                ("absent", 404, "EntryNotFound"),
            ):
                conn.request("HEAD", file + suffix)
                result = conn.getresponse()
                self.assertEqual(result.status, status)
                self.assertEqual(result.getheader("X-Error-Code"), code)
                self.assertEqual(result.getheader("X-Repo-Commit"), hub["sha"])
                if status == 200:
                    self.assertEqual(result.getheader("Content-Length"), "10")
                    self.assertRegex(result.getheader("ETag"), '^"[0-9a-f]{40}"$')
                self.assertEqual(result.read(), b"")
        finally:
            conn.close()
        (self.model / "weights.gguf").write_bytes(b"abcdefghij")
        self.assertEqual(self.get(repo + "/revision/" + hub["sha"])[0], 404)
        duplicate = server.ROOT / "Second"
        duplicate.mkdir()
        (duplicate / "different").touch()
        server.save_meta(duplicate, dict(repo=hub["id"]))
        self.assertEqual(self.get(api + "/acme/Demo")[0], 404)
        ids = [m["id"] for m in json.loads(self.get(api)[1])]
        self.assertIn(hub["localId"], ids)
        self.assertEqual(len(set(ids)), 2)

    def test_hub_card(self):
        server.save_meta(
            self.model, dict(repo="unsloth/Inkling-2-Mini-GGUF", custom="unlisted")
        )
        api = "/hf/api/models"
        repo = api + "/unsloth/Inkling-2-Mini-GGUF"
        info = json.loads(self.get(repo)[1])
        self.assertIn("multimodal", info["tags"])
        self.assertEqual(info["cardData"]["license"], "Apache-2.0")
        self.assertNotIn("pipeline_tag", info)
        self.assertNotIn("unlisted", json.dumps(info))
        query = api + "?filter=multimodal&filter=license:apache-2.0"
        self.assertEqual(json.loads(self.get(query)[1]), [info])
        self.assertEqual(json.loads(self.get(query + "&filter=tts")[1]), [])
        patch = {"id": "Sample", "kind": "tts", "tags": ["voice"], "license": ""}
        self.assertEqual(
            self.get("/api/edit", {"X-Admin-Key": server.KEY}, patch)[0], 200
        )
        updated = json.loads(self.get(repo)[1])
        self.assertNotIn("cardData", updated)
        self.assertIn("voice", updated["tags"])
        self.assertEqual(updated["pipeline_tag"], "text-to-speech")
        self.assertEqual(json.loads(self.get(query)[1]), [])
        self.assertEqual(
            json.loads(self.get(api + "?pipeline_tag=text-to-speech")[1]), [updated]
        )
        self.assertEqual(
            json.loads(self.get(api + "?pipeline_tag=text-generation")[1]), []
        )

    def test_literal_license_tag(self):
        meta = server.hub_info(
            {"cardData": {"license": ["mit", "apache-2.0"]}}, "example/model"
        )
        server.save_meta(self.model, meta)
        endpoint = "/hf/api/models"
        models = json.loads(self.get(endpoint)[1])
        tag = next(v for v in models[0]["tags"] if v.startswith("license:"))
        self.assertEqual(tag, "license:mit, apache-2.0")
        query = urlencode({"filter": [tag, "localface"]}, doseq=True)
        self.assertEqual(json.loads(self.get(endpoint + "?" + query)[1]), models)

    def test_sdk(self):
        try:
            from huggingface_hub import HfApi, hf_hub_download, snapshot_download
        except ImportError:
            self.skipTest("Install huggingface_hub to exercise SDK downloads")
        endpoint = "http://%s:%s/hf" % self.httpd.server_address
        api = HfApi(endpoint=endpoint, token=False)
        server.save_meta(
            self.model, dict(tags=["text-generation", "demo"], license="MIT")
        )
        repo = next(
            iter(
                api.list_models(
                    filter=["demo", "license:mit"], pipeline_tag="text-generation"
                )
            )
        ).id
        info = api.model_info(repo)
        self.assertEqual(info.id, repo)
        self.assertEqual(info.card_data.license, "MIT")
        self.assertEqual(info.pipeline_tag, "text-generation")
        self.assertIn("demo", info.tags)
        self.assertTrue(api.file_exists(repo, "weights.gguf"))
        self.assertFalse(api.file_exists(repo, "unknown.gguf"))
        self.assertEqual(api.list_repo_files(repo), ["weights.gguf"])
        self.assertEqual(api.get_paths_info(repo, ["weights.gguf"])[0].size, 10)
        with tempfile.TemporaryDirectory() as cache:
            options = dict(cache_dir=cache, token=False, endpoint=endpoint)
            path = hf_hub_download(repo, "weights.gguf", **options)
            self.assertEqual(Path(path).read_bytes(), b"0123456789")
        with tempfile.TemporaryDirectory() as cache:
            path = snapshot_download(
                repo, cache_dir=cache, token=False, endpoint=endpoint, revision=info.sha
            )
            self.assertEqual((Path(path) / "weights.gguf").read_bytes(), b"0123456789")

    def browser(self, action, data, cookie="", origin="http", header=True):
        host, port = self.httpd.server_address
        c = http.client.HTTPConnection(host, port, timeout=5)
        headers = {"Origin": f"{origin}://{host}:{port}", "Cookie": cookie}
        if header:
            headers["X-LocalFace"] = "1"
        try:
            c.request(
                "POST",
                server.BROWSER + action,
                body=data if isinstance(data, bytes) else json.dumps(data),
                headers=headers,
            )
            r = c.getresponse()
            return r.status, r.getheader("Set-Cookie", ""), r.read()
        finally:
            c.close()

    def test_device_login(self):
        def active(cookie):
            return json.loads(
                self.get(server.BROWSER + "session", {"Cookie": cookie})[1]
            )["signedIn"]

        self.assertFalse(active(""))
        self.assertEqual(self.browser("login", {"key": "wrong"})[0], 403)
        status, header, _ = self.browser("login", {"key": server.KEY})
        self.assertEqual(status, 200)
        for part in (
            "HttpOnly",
            "SameSite=Strict",
            "Max-Age=7776000",
            "Path=/api/localface/",
        ):
            self.assertIn(part, header)
        cookie = header.split(";")[0]
        self.assertTrue(active(cookie))
        with patch.object(server, "KEY", secrets.token_urlsafe(24)):
            self.assertFalse(active(cookie))
        edit = {"id": "Sample", "title": "Edited"}
        self.assertEqual(self.browser("edit", edit, cookie, header=False)[0], 403)
        self.assertEqual(self.browser("edit", edit, cookie, origin="null")[0], 403)
        self.assertEqual(self.browser("edit", edit, cookie)[0], 200)
        self.assertEqual(self.get("/api/edit", {"Cookie": cookie}, edit)[0], 403)
        self.assertEqual(self.browser("logout", {}, cookie)[0], 200)
        self.assertFalse(active(cookie))
        self.assertEqual(self.browser("edit", edit, cookie)[0], 401)
        _, header, _ = self.browser(
            "login", {"key": server.KEY, "remember": False}, origin="https"
        )
        self.assertNotIn("Max-Age", header)
        self.assertIn("Secure", header)
        with patch.object(server.time, "time", return_value=2100000000):
            self.assertFalse(active(header.split(";")[0]))

    def test_rolling_login(self):
        day = 86400
        start = 1800000000
        with patch.object(server.time, "time", return_value=start) as clock:
            _, header, _ = self.browser("login", {"key": server.KEY})
            cookie = header.split(";")[0]
            marker = next((server.ROOT / server.SESSION_DIR).iterdir())
            before = marker.stat().st_ino
            clock.return_value += 600
            self.assertIn(
                f"Max-Age={server.TTL - 600}", self.browser("session", {}, cookie)[1]
            )
            self.assertEqual(marker.stat().st_ino, before)
            for days in (89, 178, 267):
                clock.return_value = start + days * day
                self.assertEqual(
                    self.browser("session", {}, cookie, header=False)[0], 403
                )
                _, header, body = self.browser("session", {}, cookie, origin="https")
                self.assertTrue(json.loads(body)["signedIn"])
                for flag in (
                    cookie,
                    "Secure",
                    "HttpOnly",
                    "SameSite=Strict",
                    "Max-Age=7776000",
                ):
                    self.assertIn(flag, header)
            clock.return_value += 89 * day
            status, header, _ = self.browser(
                "edit", {"id": "Sample", "title": "Test"}, cookie
            )
            self.assertEqual(status, 200)
            self.assertIn("Max-Age=7776000", header)
            clock.return_value += 89 * day
            self.assertTrue(
                json.loads(self.get(server.BROWSER + "session", {"Cookie": cookie})[1])[
                    "signedIn"
                ]
            )
            clock.return_value += day
            _, header, body = self.browser("session", {}, cookie)
            self.assertFalse(json.loads(body)["signedIn"])
            self.assertFalse(header)

    def test_temporary_and_legacy_login(self):
        start = 1800000000
        with patch.object(server.time, "time", return_value=start) as clock:
            _, header, _ = self.browser("login", {"key": server.KEY, "remember": False})
            cookie = header.split(";")[0]
            token = cookie.split("=")[1]
            host, port = self.httpd.server_address
            marker = next((server.ROOT / server.SESSION_DIR).iterdir())
            clock.return_value += 86000
            self.assertFalse(self.browser("session", {}, cookie)[1])
            clock.return_value += 400
            self.assertFalse(
                json.loads(self.browser("session", {}, cookie)[2])["signedIn"]
            )
            for lifetime in (86400, 86401):
                expiry = str(clock.return_value + lifetime)
                value = f"localface:{token}:{host}:{port}:{expiry}"
                marker.write_text(
                    expiry
                    + " "
                    + hmac.digest(server.KEY.encode(), value.encode(), "sha256").hex()
                )
                _, header, body = self.browser("session", {}, cookie)
                self.assertTrue(json.loads(body)["signedIn"])
                self.assertEqual("Max-Age=7776000" in header, lifetime > 86400)
            self.browser("logout", {}, cookie)
            self.assertFalse(
                json.loads(self.browser("session", {}, cookie)[2])["signedIn"]
            )

    def test_device_record_integrity(self):
        _, header, _ = self.browser("login", {"key": server.KEY})
        marker = next((server.ROOT / server.SESSION_DIR).iterdir())
        self.assertNotIn(server.KEY, marker.read_text())
        self.assertNotIn(header.split(";")[0].split("=")[1], marker.read_text())
        marker.write_text("2100000000 " + "0" * 64)
        self.assertEqual(
            self.browser("edit", {"id": "Sample"}, header.split(";")[0])[0], 401
        )

    def test_upload(self):
        _, header, _ = self.browser("login", {"key": server.KEY})
        cookie = header.split(";")[0]

        def frame(name, paths):
            manifest = json.dumps(
                dict(
                    id=name,
                    files=[dict(name=p, size=4) for p in paths],
                    kind="tts",
                    tags=["test"],
                    runtimes=["Tool"],
                )
            ).encode()
            return f"{len(manifest):08d}".encode() + manifest + b"abcd" * len(paths)

        blob = frame("New model", ["sub/a.gguf", "vocab/model.json"])
        self.assertEqual(self.browser("upload", blob)[0], 401)
        self.assertEqual(self.browser("upload", blob, cookie)[0], 201)
        self.assertEqual((server.ROOT / "New model/sub/a.gguf").read_bytes(), b"abcd")
        model = server.catalog("New model")[0]
        self.assertEqual(
            (model["kind"], model["tags"], model["runtimes"]),
            ("tts", ["test"], ["Tool"]),
        )
        self.assertEqual(self.browser("upload", blob, cookie)[0], 409)
        for paths in (
            [".hidden"],
            ["../file"],
            ["sub/.tmp/file"],
            ["duplicate", "duplicate"],
            ["foo.part"],
        ):
            self.assertEqual(
                self.browser("upload", frame("New", paths), cookie)[0], 400
            )
        self.assertEqual(
            self.browser("upload", frame("New", ["file"])[:-1], cookie)[0], 400
        )
        self.assertFalse((server.ROOT / "New").exists())

    def test_check_space(self):
        headers = {"X-Admin-Key": server.KEY}
        with patch.object(server.shutil, "disk_usage") as usage:
            usage.return_value.free = server.RESERVE + 9
            self.assertEqual(self.get("/api/space", data={"bytes": 10})[0], 403)
            status, body = self.get("/api/space", headers, {"bytes": 9})
            self.assertEqual(status, 200)
            self.assertEqual(
                json.loads(body),
                {"needed": server.RESERVE + 9, "available": server.RESERVE + 9},
            )
            self.assertEqual(self.get("/api/space", headers, {"bytes": -1})[0], 400)
            status, body = self.get("/api/space", headers, {"bytes": 10})
            self.assertEqual(status, 507)
            self.assertIn(b"available", body)
            usage.side_effect = OSError()
            self.assertEqual(self.get("/api/space", headers, {"bytes": 0})[0], 507)
            usage.assert_called_with(server.ROOT)

    def test_upload_space(self):
        manifest = json.dumps(
            dict(id="New", files=[dict(name=n, size=4) for n in ("one", "two")])
        ).encode()
        body = f"{len(manifest):08d}".encode() + manifest + b"abcdefgh"
        _, header, _ = self.browser("login", {"key": server.KEY})
        cookie = header.split(";")[0]
        with (
            patch.object(server.shutil, "disk_usage") as usage,
            patch.object(server, "RECHECK", 4),
        ):
            usage.return_value.free = server.RESERVE + 7
            self.assertEqual(self.browser("upload", body, cookie)[0], 507)
            usage.side_effect = [
                SimpleNamespace(free=server.RESERVE + 8),
                SimpleNamespace(free=server.RESERVE + 3),
            ]
            self.assertEqual(self.browser("upload", body, cookie)[0], 507)
            usage.side_effect = None
            usage.return_value.free = server.RESERVE + 8
            with patch.object(
                server, "save_meta", side_effect=OSError(errno.ENOSPC, "full")
            ):
                status, _, reply = self.browser("upload", body, cookie)
                self.assertEqual(status, 507)
                self.assertIn(b"destination disk", reply)
            self.assertEqual(
                set(server.ROOT.iterdir()),
                {self.model, server.ROOT / server.SESSION_DIR},
            )
            self.assertEqual(self.browser("upload", body, cookie)[0], 201)

    def test_download_space(self):
        def attempt(**kwargs):
            self.assertTrue(server.LOCK.acquire(False))
            server.download(dict(id="New", **kwargs))
            self.assertEqual(server.TASK["state"], "error")
            self.assertIn("available", server.TASK["message"])
            self.assertEqual(list(server.ROOT.iterdir()), [self.model])

        info = dict(revision="v", files=[dict(name=n, size=4) for n in ("a", "b")])
        direct = dict(filename="data", url="https://example.org/file")
        with (
            patch.object(server.shutil, "disk_usage") as usage,
            patch.object(server, "lookup", return_value=info),
            patch.object(server, "upstream") as request,
        ):
            usage.return_value.free = server.RESERVE + 7
            attempt(repo="example/model", revision="v", files=["a", "b"])
            request.assert_not_called()
            response = request.return_value.__enter__.return_value
            response.getheader.side_effect = lambda k, *args: (
                "8" if k == "Content-Length" else ""
            )
            attempt(**direct)
            response.read.assert_not_called()
            response.getheader.side_effect = None
            response.getheader.return_value = ""
            response.read.side_effect = [b"1234", b"5678", b""]
            usage.side_effect = [
                SimpleNamespace(free=server.RESERVE + n) for n in (7, 7, 7, 3)
            ]
            attempt(**direct)
            self.assertEqual(response.read.call_count, 2)

    def test_interrupted_upload(self):
        import io

        manifest = json.dumps(
            {"id": "Partial", "files": [{"name": "test.bin", "size": 10}]}
        ).encode()
        body = f"{len(manifest):08d}".encode() + manifest + b"short"
        with self.assertRaises(ValueError):
            server.receive_upload(io.BytesIO(body), len(body) + 5)
        self.assertFalse((server.ROOT / "Partial").exists())
        self.assertEqual(list(server.ROOT.glob(".localface-import-*")), [])
