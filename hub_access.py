"""Scoped Hugging Face transport for Studio and the LocalFace NAS."""

import http.client
import json
import re
import socket
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

PROVIDERS = ("pia", "mullvad")
CARD = re.compile(r"https://(?:www\.)?abliteratedmodels\.org/([a-zA-Z0-9_-]{1,255})/?")
REPO = re.compile(r"[A-Za-z0-9_][\w.-]{0,95}/[A-Za-z0-9_][\w.-]{0,95}", re.ASCII)


def mac_interface(provider):
    names = (
        [
            "/usr/local/bin/piactl",
            "/Applications/Private Internet Access.app/Contents/MacOS/piactl",
        ]
        if provider == "pia"
        else [
            "/usr/local/bin/mullvad",
            "/Applications/Mullvad VPN.app/Contents/Resources/mullvad",
        ]
    )

    def output(args):
        return subprocess.check_output(
            args, timeout=8, stderr=subprocess.DEVNULL, text=True
        ).strip()

    try:
        cli = next(p for p in names if Path(p).is_file())
        status = output(
            [cli, "get", "connectionstate"] if provider == "pia" else [cli, "status"]
        )
        if not re.match(r"^Connected\b", status, re.I):
            raise ValueError()
        routes = output(["/sbin/route", "-n", "get", "1.1.1.1"])
        return re.search(r"interface:\s*(utun\d+)\b", routes)[1]
    except (ValueError, TypeError, StopIteration, OSError, subprocess.SubprocessError):
        raise ValueError(
            f"Open {'PIA' if provider == 'pia' else 'Mullvad'} on the Mac, sign in and connect the full tunnel. No direct fallback."
        ) from None


class Route:
    def __init__(self, provider="off", account=False, *, nas=False):
        if provider not in (*PROVIDERS, "off") or type(account) != bool:
            raise ValueError("Choose a supported download route.")
        self.nas = nas
        self.provider = provider
        self.account = account
        self.interface = (
            mac_interface(provider) if not nas and provider != "off" else None
        )

    def connection(self, host):
        if self.nas and self.provider != "off":
            conn = http.client.HTTPSConnection(
                "localface-" + self.provider, 8888, timeout=60
            )
            conn.set_tunnel(host, 443)
            return conn
        conn = http.client.HTTPSConnection(host, timeout=60)
        if self.interface:
            if mac_interface(self.provider) != self.interface:
                raise ValueError("VPN changed. Reconnect and retry.")

            def bound(address, *args, **kw):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    sock.settimeout(60)
                    sock.setsockopt(
                        socket.IPPROTO_IP,
                        getattr(socket, "IP_BOUND_IF", 25),
                        socket.if_nametoindex(self.interface),
                    )
                    sock.connect(address)
                    return sock
                except Exception:
                    sock.close()
                    raise

            conn._create_connection = bound
        return conn

    def token(self):
        path = (
            Path(__file__).with_name(".huggingface.key")
            if self.nas
            else Path.home() / ".cache/huggingface/token"
        )
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 512:
            key = path.read_text().strip()
            if re.fullmatch("hf_[A-Za-z0-9]{8,}", key):
                return key
        raise ValueError(
            "Configure a Hugging Face read token on the NAS."
            if self.nas
            else "Run hf auth login on the Mac with a read token first."
        )

    def get(self, url):
        try:
            for hop in range(8):
                u = urlsplit(url)
                host = u.hostname
                if (
                    u.scheme != "https"
                    or not host
                    or u.netloc != host
                    or not (
                        host
                        in (
                            "www.abliteratedmodels.org",
                            "abliteratedmodels.org",
                            "huggingface.co",
                            "hf.co",
                        )
                        or host.endswith((".hf.co", ".huggingface.co"))
                    )
                ):
                    raise ValueError("Unsupported model host or redirect.")
                conn = self.connection(host)
                headers = {"User-Agent": "LocalFace/1", "Connection": "close"}
                if self.account and not hop and host == "huggingface.co":
                    headers["Authorization"] = "Bearer " + self.token()
                conn.request(
                    "GET", u.path + ("?" + u.query if u.query else ""), headers=headers
                )
                res = conn.getresponse()
                if res.status == 200:
                    return res
                location = res.getheader("Location")
                res.close()
                if res.status not in (301, 302, 303, 307, 308) or not location:
                    raise ValueError(
                        f"Model host HTTP {res.status}. Check the model page, account access and license."
                    )
                url = urljoin(url, location)
        except (OSError, http.client.HTTPException):
            raise ValueError(
                f"Download connection failed ({self.provider}). Check your network and chosen VPN. No alternate route was used."
            ) from None
        raise ValueError("Too many model redirects.")

    def lookup(self, repo):
        if not REPO.fullmatch(repo):
            raise ValueError("Choose a Hugging Face model.")
        with self.get(
            "https://huggingface.co/api/models/" + repo + "?blobs=true"
        ) as response:
            data = json.loads(response.read(16 * 1024**2))
        files = []
        for f in data["siblings"]:
            name = f["rfilename"]
            if any(not x or x.startswith(".") or "\\" in x for x in name.split("/")):
                continue
            files.append(
                dict(
                    name=name,
                    size=f.get("size", 0),
                    sha256=(f.get("lfs") or {}).get("sha256"),
                )
            )
        return dict(
            repo=repo,
            revision=data["sha"],
            files=files,
            metadata=dict(tags=data.get("tags") or []),
            gated=bool(data.get("gated")),
            license=str((data.get("cardData") or {}).get("license") or "")[:120],
        )

    def index(self, url):
        if not CARD.fullmatch(url):
            raise ValueError("Paste an Abliterated Models model card.")
        with self.get(url) as response:
            parser = Card()
            parser.feed(response.read(2000000).decode("utf8", "replace"))
        return dict(repositories=parser.choices())

    def weight(self, repo, revision, name):
        if (
            not REPO.fullmatch(repo)
            or not re.fullmatch("[a-f0-9]{40}", revision)
            or any(t in ("", ".", "..") for t in name.split("/"))
        ):
            raise ValueError("Invalid snapshot path.")
        return self.get(
            f"https://huggingface.co/{repo}/resolve/{revision}/" + quote(name)
        )


class Card(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.base = set()
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href") or ""
            repo = href.removeprefix("https://huggingface.co/").rstrip("/")
            self.current = None
            if href.startswith("https://huggingface.co/") and REPO.fullmatch(repo):
                self.links.append(repo)
                self.current = repo

    def handle_data(self, data):
        if self.current and "base model" in data.lower():
            self.base.add(self.current)

    def handle_endtag(self, tag):
        if tag == "a":
            self.current = None

    def choices(self):
        choices = [v for v in dict.fromkeys(self.links) if v not in self.base]
        if not choices:
            raise ValueError(
                "No Hugging Face sources on this page. Paste a model card or repository link."
            )

        def rank(v):
            bits = v.lower()
            return (
                0
                if "mlx" in bits and "4bit" in bits
                else 1
                if "gguf" in bits
                else 2
                if "mlx" in bits
                else 3
            )

        return sorted(choices, key=rank)[:500]
