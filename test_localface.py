"""Network-independent tests. All fixture data is synthetic."""

import http.client
import json
import os
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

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
                "POST" if data else "GET",
                path,
                json.dumps(data) if data else None,
                headers or {},
            )
            res = with_connection.getresponse()
            return res.status, res.read()
        finally:
            with_connection.close()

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
