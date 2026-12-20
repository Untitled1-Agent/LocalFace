"""LocalFace: a LAN model library. No database or inference runtime."""

import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

ROOT = Path(os.environ.get("LIBRARY", "/models")).resolve()
KEY = os.environ.get("ADMIN_KEY") or secrets.token_urlsafe(24)
if not os.environ.get("ADMIN_KEY"):
    print("Temporary admin key:", KEY, flush=True)
TASK = {"state": "idle"}
LOCK = threading.Lock()
os.umask(0o002)


def safe(name):
    parts = name.split("/")
    if any(
        not p
        or p.startswith(".")
        or "\\" in p
        or any(ord(c) < 32 for c in p)
        or p.endswith((".part", ".tmp", ".crdownload"))
        for p in parts
    ):
        raise ValueError("Invalid or hidden path")
    path = ROOT
    for p in parts:
        path /= p
        if path.is_symlink():
            raise ValueError("Links are not supported")
    return path


def catalog(query):
    groups = []
    for folder in sorted(ROOT.iterdir(), key=lambda p: p.name.lower()):
        if folder.name.startswith(".") or folder.is_symlink() or not folder.is_dir():
            continue
        files = []
        for f in sorted(folder.rglob("*")):
            try:
                rel = f.relative_to(ROOT).as_posix()
                if safe(rel).is_file():
                    st = f.stat()
                    files.append(
                        dict(
                            name=f.relative_to(folder).as_posix(),
                            size=st.st_size,
                            url="/files/" + quote(rel),
                            modified=int(st.st_mtime),
                        )
                    )
            except (OSError, ValueError):
                continue
        try:
            meta = (
                json.loads((folder / ".localface.json").read_text())
                if not (folder / ".localface.json").is_symlink()
                and (folder / ".localface.json").is_file()
                and (folder / ".localface.json").stat().st_size < 1024 * 1024
                else {}
            )
            if not isinstance(meta, dict):
                meta = {}
        except (OSError, ValueError):
            meta = {}
        item = dict(
            id=folder.name,
            files=files,
            size=sum(f["size"] for f in files),
            **{
                k: str(meta.get(k, ""))
                for k in ("title", "description", "repo", "revision")
            },
        )
        if (
            files
            and query.casefold() in json.dumps(item, ensure_ascii=False).casefold()
        ):
            groups.append(item)
    return groups


def upstream(url):
    # Connect to the checked public address, retaining TLS hostname verification.
    for _ in range(8):
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username
            or u.password
            or u.port not in (443, None)
        ):
            raise ValueError("Use a public HTTPS link on port 443")
        addr = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(a[4][0]) for a in addr]
        if not all(i.is_global and not i.is_multicast for i in ips):
            raise ValueError("Only public download hosts are allowed")
        conn = http.client.HTTPSConnection(
            u.hostname, timeout=90, context=ssl.create_default_context()
        )
        conn._create_connection = lambda *a, **k: socket.create_connection(
            (str(ips[0]), 443), timeout=90
        )
        conn.request(
            "GET",
            u.path + ("?" + u.query if u.query else "") or "/",
            headers={"User-Agent": "LocalFace/1", "Connection": "close"},
        )
        res = conn.getresponse()
        if res.status == 200:
            return res
        location = res.getheader("Location")
        res.close()
        if res.status not in (301, 302, 303, 307, 308) or not location:
            raise ValueError(
                f"Upstream HTTP {res.status}. Check the public URL or repository."
            )
        url = urljoin(url, location)
    raise ValueError("Too many redirects")


def lookup(repo):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or any(
        x.startswith(".") for x in repo.split("/")
    ):
        raise ValueError("Use owner/model")
    with upstream(
        "https://huggingface.co/api/models/" + quote(repo) + "?blobs=true"
    ) as res:
        data = json.loads(res.read(16 * 1024 * 1024))
    files = []
    for f in data["siblings"]:
        try:
            safe(f["rfilename"])
        except ValueError:
            continue
        files.append(
            dict(
                name=f["rfilename"],
                size=f.get("size", 0),
                sha256=(f.get("lfs") or {}).get("sha256"),
            )
        )
    return dict(repo=repo, revision=data["sha"], files=files)


def save_meta(folder, meta):
    tmp = folder / (".meta-" + secrets.token_hex(8))
    with tmp.open("x") as f:
        json.dump(meta, f)
    tmp.replace(folder / ".localface.json")


def download(data):
    global TASK
    try:
        folder = safe(data["id"])
        repo = data.get("repo", "")
        if repo:
            info = lookup(repo)
            if info["revision"] != data["revision"]:
                raise ValueError("Repository changed. Preview it again.")
            files = [f for f in info["files"] if f["name"] in data["files"]]
            if not files or len(files) != len(data["files"]):
                raise ValueError("Select valid files")
            for f in files:
                f["url"] = (
                    "https://huggingface.co/"
                    + quote(repo)
                    + "/resolve/"
                    + info["revision"]
                    + "/"
                    + quote(f["name"])
                )
        else:
            files = [
                dict(name=data["filename"], url=data["url"], sha256=data.get("sha256"))
            ]
        if folder.exists():
            raise ValueError("Folder already exists. Choose another name.")
        stage = ROOT / (".localface-import-" + secrets.token_hex(12))
        stage.mkdir()
        try:
            for i, f in enumerate(files):
                safe(f["name"])
                target = stage / f["name"]
                target.parent.mkdir(parents=True, exist_ok=True)
                with upstream(f["url"]) as response, target.open("xb") as out:
                    if response.getheader("Content-Type", "").startswith("text/html"):
                        raise ValueError(
                            "This URL returned a web page. Use a direct file link."
                        )
                    total = int(
                        response.getheader("Content-Length") or f.get("size") or 0
                    )
                    sha = hashlib.sha256()
                    TASK = dict(
                        state="downloading",
                        file=f["name"],
                        index=i + 1,
                        count=len(files),
                        done=0,
                        total=total,
                    )
                    while chunk := response.read(1024 * 1024):
                        out.write(chunk)
                        sha.update(chunk)
                        TASK["done"] += len(chunk)
                    if (
                        not out.tell()
                        or (total and out.tell() != total)
                        or (f.get("size") and f["size"] != out.tell())
                    ):
                        raise ValueError("Incomplete file")
                    if f.get("sha256") and sha.hexdigest() != f["sha256"].lower():
                        raise ValueError("Checksum mismatch")
            save_meta(stage, dict(repo=repo, revision=info["revision"] if repo else ""))
            if folder.exists():
                raise ValueError("Destination appeared during import")
            stage.rename(folder)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        TASK = dict(state="complete", file=data["id"])
    except Exception as e:
        message = (
            str(e)
            if isinstance(e, ValueError)
            else {
                PermissionError: "The service cannot write to this share. Check permissions.",
                TimeoutError: "The download timed out. Please try again.",
                OSError: "Check storage space and network access.",
            }.get(type(e), "Download failed. Check the source and try again.")
        )
        TASK = dict(state="error", message=message)
    finally:
        LOCK.release()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(120)

    def log_message(self, *args):
        pass

    def send(self, data, status=200, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        u = urlsplit(self.path)
        if u.path == "/":
            return self.send(
                Path(__file__).with_name("index.html").read_bytes(),
                kind="text/html; charset=utf-8",
            )
        if u.path == "/api/models":
            return self.send(catalog(parse_qs(u.query).get("q", [""])[0]))
        if u.path == "/api/status":
            return self.send(TASK)
        if not u.path.startswith("/files/"):
            return self.send({}, 404)
        try:
            path = safe(unquote(u.path[7:]))
            if not path.is_file():
                raise ValueError()
            file = path.open("rb")
        except (ValueError, OSError):
            return self.send({}, 404)
        with file:
            size = os.fstat(file.fileno()).st_size
            start, end = 0, size - 1
            r = self.headers.get("Range")
            if r:
                m = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", r)
                if m and any(m.groups()):
                    a, b = m.groups()
                    start = int(a) if a else max(0, size - int(b))
                    end = min(end, int(b)) if a and b else end
                else:
                    start = size
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
            self.send_response(206 if r else 200)
            self.send_header("Accept-Ranges", "bytes")
            if r:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''" + quote(path.name),
            )
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            if self.command != "HEAD" and size:
                try:
                    self.connection.sendfile(file, start, end - start + 1)
                except (BrokenPipeError, ConnectionResetError):
                    pass

    do_HEAD = do_GET

    def do_POST(self):
        global TASK
        if not hmac.compare_digest(
            self.headers.get("X-Admin-Key", "").encode(), KEY.encode()
        ):
            return self.send({"error": "Check your admin key"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length < 1024 * 1024:
                raise ValueError("Invalid request length")
            data = json.loads(self.rfile.read(length))
            if self.path == "/api/preview":
                return self.send(lookup(data["repo"]))
            name = data["id"]
            if "/" in name:
                raise ValueError("Use a single folder name")
            folder = safe(name)
            if self.path == "/api/edit" and folder.is_dir():
                meta = next(m for m in catalog("") if m["id"] == name)
                save_meta(
                    folder,
                    dict(
                        title=data["title"],
                        description=data["description"],
                        repo=meta["repo"],
                        revision=meta["revision"],
                    ),
                )
                return self.send({"ok": True})
            if self.path != "/api/import":
                return self.send({}, 404)
            if folder.exists():
                return self.send(
                    {"error": "That folder already exists. Choose another name."}, 409
                )
            if data.get("repo"):
                if (
                    not data.get("files")
                    or not isinstance(data["files"], list)
                    or not data.get("revision")
                ):
                    raise ValueError("Preview the repository and select files first")
            else:
                safe(data["filename"])
                if not data["url"].startswith("https://"):
                    raise ValueError("Use a public HTTPS link")
                if data.get("sha256") and not re.fullmatch(
                    "[a-fA-F0-9]{64}", data["sha256"]
                ):
                    raise ValueError("Enter a 64-digit SHA-256 checksum")
            if not LOCK.acquire(False):
                return self.send({"error": "Another import is running"}, 409)
            TASK = {"state": "starting"}
            threading.Thread(target=download, args=(data,), daemon=True).start()
            return self.send(TASK, 202)
        except Exception as e:
            return self.send(
                {
                    "error": str(e)
                    if isinstance(e, ValueError)
                    else "Invalid request or upstream unavailable"
                },
                400,
            )


if __name__ == "__main__":
    # Reserved temporary directories contain only unfinished imports.
    for entry in ROOT.glob(".localface-import-*"):
        if (
            re.fullmatch(r"[.]localface-import-[a-f0-9]{24}", entry.name)
            and not entry.is_symlink()
            and entry.is_dir()
        ):
            shutil.rmtree(entry, ignore_errors=True)
    ThreadingHTTPServer(("0.0.0.0", 8090), Handler).serve_forever()
