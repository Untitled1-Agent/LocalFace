"""LocalFace: a LAN model library. No database or inference runtime."""

import releases
import origins
import errno
import functools
import hashlib
import html
from html.parser import HTMLParser
import queue
import tempfile
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import ssl
import stat
import threading
import time
from collections import Counter
from contextlib import ExitStack, contextmanager
from http.cookies import CookieError, SimpleCookie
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


PACKAGES = json.loads(Path(__file__).with_name("packages.json").read_text())
KINDS = (
    "language",
    "image",
    "video",
    "adapter",
    "stt",
    "tts",
    "draft",
    "runtime",
    "other",
)


MODALITIES = (
    "text",
    "image",
    "audio",
    "video",
    "code",
    "document",
    "embeddings",
    "3d",
    "other",
)
ACCESS = ("unknown", "open-weights", "open-source", "restricted")
FIELDS = ("inputs", "outputs", "producer", "quantizer", "license", "openness", "tags")
CARD_LIMIT = 1024 * 1024
EDIT_LOCK = threading.Lock()


def clean_text(value, limit):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or any(ord(c) < 32 or not c.isprintable() for c in value)
    ):
        raise ValueError(f"Use plain text, at most {limit} characters")
    return value.strip()


def field(key, value):
    if key in ("inputs", "outputs", "tags"):
        if not isinstance(value, list) or len(value) > 32:
            raise ValueError("Select up to 32 entries")
        values = {}
        for entry in value:
            entry = clean_text(entry, 80)
            if not entry or "," in entry:
                raise ValueError("Enter tags separated by commas")
            if key != "tags":
                entry = entry.lower()
                if entry not in MODALITIES:
                    raise ValueError("Unknown input or output type")
            values.setdefault(entry.casefold(), entry)
        return list(values.values())
    if key == "openness" and value not in ACCESS:
        raise ValueError("Unknown openness")
    return clean_text(value, 240 if key == "license" else 120)


def model_info(data):
    return {k: field(k, data[k]) for k in FIELDS if k in data}


# Public model-card snapshots for local use. Keep the original producer
# separate from the repository that publishes a conversion.
PUBLIC_VARIANTS = {
    "thinkingmachines/inkling-2-mini": ("Thinking Machines Lab", "Inkling", False, ""),
    "unsloth/inkling-2-mini-gguf": (
        "Thinking Machines Lab",
        "Inkling",
        False,
        "Unsloth",
    ),
    "mlx-community/inkling-2-mini-oq4e-mtp": (
        "Thinking Machines Lab",
        "Inkling",
        False,
        "MLX Community",
    ),
    "qwen/qwen4-35b-a3b": ("Qwen / Alibaba", "Qwen", True, ""),
    "unsloth/qwen4-35b-a3b-gguf": ("Qwen / Alibaba", "Qwen", True, "Unsloth"),
    "meta-models/muse-glimmer-30b": ("Meta", "Muse Glimmer", False, ""),
    "meta-models/muse-glimmer-30b-gguf": ("Meta", "Muse Glimmer", False, ""),
    "meta-models/muse-glimmer-1.5-30b": ("Meta", "Muse Glimmer", True, ""),
    "ggml-org/muse-glimmer-1.5-30b-gguf": ("Meta", "Muse Glimmer", True, "ggml-org"),
}


def public_card(repo):
    key = repo.lower()
    if key in PUBLIC_VARIANTS:
        producer, family, video, quantizer = PUBLIC_VARIANTS[key]
        return dict(
            producer=producer,
            quantizer=quantizer,
            inputs=["text", "image"] + (["video"] if video else []),
            outputs=["text"],
            license="Apache-2.0",
            openness="open-weights",
            tags=[family, "multimodal"],
        )
    if key in ("incoai/inkling-2-mini-dflash2", "incoai/qwen4-35b-a3b-dflash2"):
        return dict(
            producer="incoai",
            license="Apache-2.0",
            openness="open-weights",
            tags=["DFlash2", "speculative decoding", "draft"],
        )
    if key == "openai/whisper-large-v3-turbo":
        return dict(
            producer="OpenAI",
            inputs=["audio"],
            outputs=["text"],
            license="MIT",
            openness="open-weights",
            tags=["Whisper", "STT", "multilingual"],
        )
    return {}


def offline_info(item):
    kind = item["kind"]
    details = {
        "inputs": [],
        "outputs": [],
        "producer": "",
        "quantizer": "",
        "license": "",
        "openness": "unknown",
        "tags": [],
    }
    if kind == "language":
        details.update(inputs=["text"], outputs=["text"])
    elif kind in ("image", "video"):
        details.update(inputs=["text"], outputs=[kind], tags=[kind + " generation"])
    elif kind == "adapter":
        details.update(tags=["adapter"])
    elif kind == "tts":
        details.update(inputs=["text"], outputs=["audio"], tags=["TTS"])
    elif kind == "stt":
        details.update(inputs=["audio"], outputs=["text"], tags=["STT"])
    details.update(public_card(item["repo"]))
    name = item["id"]
    package = PACKAGES.get(name)
    if package and any(
        f["name"] == package["name"] and f["size"] == package["size"]
        for f in item["files"]
    ):
        if name.startswith("Runtime-ComfyUI-") and kind == "runtime":
            details.update(
                producer="Comfy-Org",
                inputs=["text", "image", "video"],
                outputs=["image", "video"],
                tags=[
                    "ComfyUI",
                    "image generation",
                    "video generation",
                    "Apple silicon",
                    "online setup",
                ],
            )
        if name == "STT-Whisper-Turbo":
            details.update(public_card("openai/whisper-large-v3-turbo"))
        elif name.startswith("TTS-Piper-"):
            language = (
                ["German", "de_DE", "Thorsten"]
                if "-de_DE-" in name
                else ["English", "en_US", "Lessac"]
            )
            details.update(
                producer="Piper / Rhasspy",
                tags=["Piper", "TTS", *language, "single speaker", "22050 Hz"],
            )
    return details


PIPELINE_IO = {
    "text-generation": (["text"], ["text"]),
    "image-text-to-text": (["image", "text"], ["text"]),
    "image-to-text": (["image"], ["text"]),
    "text-to-image": (["text"], ["image"]),
    "image-to-image": (["image"], ["image"]),
    "text-to-video": (["text"], ["video"]),
    "image-to-video": (["image"], ["video"]),
    "video-to-video": (["video"], ["video"]),
    "text-to-speech": (["text"], ["audio"]),
    "text-to-audio": (["text"], ["audio"]),
    "automatic-speech-recognition": (["audio"], ["text"]),
    "audio-text-to-text": (["audio", "text"], ["text"]),
    "video-text-to-text": (["video", "text"], ["text"]),
    "feature-extraction": (["text"], ["embeddings"]),
    "sentence-similarity": (["text"], ["embeddings"]),
}
PIPELINES = set(PIPELINE_IO) | {
    "text-classification",
    "token-classification",
    "translation",
    "summarization",
    "question-answering",
    "image-classification",
    "audio-classification",
    "object-detection",
    "fill-mask",
    "text2text-generation",
    "audio-to-audio",
    "visual-question-answering",
}


ADAPTER_TAGS = {
    "lora",
    "lycoris",
    "adapter",
    "peft",
    "textual-inversion",
    "controlnet",
    "locon",
    "dora",
}
MEDIA_TASKS = {
    k: v[1][0] for k, v in PIPELINE_IO.items() if v[1] in (["image"], ["video"])
}


def generation_kind(tags):
    if not isinstance(tags, list):
        return None
    names = [tag.casefold() for tag in tags if isinstance(tag, str)]
    if ADAPTER_TAGS.intersection(names):
        return "adapter"
    if names and names[0] in PIPELINES:
        return MEDIA_TASKS.get(names[0])
    supported = {MEDIA_TASKS[name] for name in names if name in MEDIA_TASKS}
    return next(iter(supported)) if len(supported) == 1 else None


def hub_info(data, repo):
    # The uploader is often a repackager. A repository alone cannot establish
    # either its upstream author or how openly the model was developed.
    card = data.get("cardData")
    if not isinstance(card, dict):
        card = {}
    task = data.get("pipeline_tag")
    out = {}
    if isinstance(task, str) and task in PIPELINE_IO:
        out["inputs"], out["outputs"] = PIPELINE_IO[task]
    tags = data.get("tags", [])
    if not isinstance(tags, list):
        tags = []
    if data.get("library_name") in ("diffusers", "peft"):
        tags = [data["library_name"], *tags]
    if isinstance(task, str):
        tags = [task] + tags
    valid = []
    for tag in tags:
        if (
            not isinstance(tag, str)
            or not tag
            or ":" in tag
            or "," in tag
            or len(tag) > 80
            or not tag.isprintable()
            or not tag.strip()
        ):
            continue
        valid.append(tag)
        if len(valid) == 32:
            break
    if valid:
        out["tags"] = field("tags", valid)
    license_id = card.get("license") or next(
        (
            tag[8:]
            for tag in tags
            if isinstance(tag, str) and tag.startswith("license:")
        ),
        None,
    )
    if license_id == "other":
        license_id = card.get("license_name") or license_id
    if isinstance(license_id, list) and all(isinstance(s, str) for s in license_id):
        license_id = ", ".join(license_id)
    for k, value in (
        ("license", license_id),
        ("producer", card.get("model_creator")),
        ("quantizer", card.get("quantized_by")),
    ):
        if value:
            try:
                out[k] = field(k, value)
            except ValueError:
                pass
    curated = public_card(repo)
    if curated:
        combined = curated["tags"] + out.get("tags", [])
        if out.get("license") and out["license"].lower() != curated["license"].lower():
            curated.pop("license")
            curated["openness"] = "unknown"
        if data.get("gated") not in (False, None, "false"):
            curated["openness"] = "unknown"
        out.update(curated)
        out["tags"] = field("tags", combined[:32])
    return out


def read_card(folder):
    path = folder / ".localface.json"
    if path.is_symlink():
        raise ValueError("Metadata must be a regular file")
    if not path.exists():
        return {}
    if not path.is_file() or path.stat().st_size >= CARD_LIMIT:
        raise ValueError("Check the metadata file")
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("Invalid metadata file")
    return data


def matches(item, filters):
    for k in FIELDS:
        if k not in filters:
            continue
        values = item[k] if isinstance(item[k], list) else [item[k]]
        if not {v.casefold() for v in values}.intersection(
            v.casefold() for v in filters[k]
        ):
            return False
    return True


def search_text(item):
    values = [
        item["kind"],
        item["openness"].replace("-", " "),
        *item["runtimes"],
        item["draft"],
    ]
    if item["kind"] in ("image", "video"):
        values.append("generation")
    if item["kind"] == "adapter":
        values.append("adapters")
    if item["kind"] == "stt":
        values.append("speech to text")
    if item["kind"] == "tts":
        values.append("text to speech")
    if item["openness"] == "open-source":
        values.append("fully open source")
    for k in ("id", "title", "description", "repo", "revision", *FIELDS):
        values.extend(item[k] if isinstance(item[k], list) else [item[k]])
    values.extend((item.get("originUrl", ""), item.get("originRevision", "")))
    if item.get("civiSource"):
        values.extend(("Civitai", item["civiSource"]))
    if item.get("civitai"):
        values.extend(str(v) for v in item["civitai"].values())
    values.extend(f["name"] for f in item["files"])
    return " ".join(values).casefold()


def search_matches(item, query):
    text = search_text(item)
    words = query.casefold().split()
    if all(word in text for word in words):
        return True

    # Match equivalent separators in titles, repository IDs and filenames.
    def normalized(value):
        return re.sub(r"[ ._/-]+", " ", value)

    title = normalized(text)
    return all(
        word in text or (normalized(word).strip() and normalized(word) in title)
        for word in words
    )


_ADAPTER_MARKER = re.compile(
    r"(?:^|[^a-z0-9])(?:lo-?ras?|lycoris|locon|dora|adapter_model)(?:[^a-z0-9]|$)",
    re.I,
)
_WEIGHT_FILES = (".safetensors", ".sft", ".gguf", ".ckpt", ".pt", ".pth", ".bin")


def classify(name, files=()):
    if name.startswith("Runtime-"):
        return "runtime"
    for prefix, kind in (
        ("Image-", "image"),
        ("Video-", "video"),
        ("Adapter-", "adapter"),
    ):
        if name.startswith(prefix):
            return kind
    if name.startswith("STT-"):
        return "stt"
    if name.startswith("TTS-"):
        return "tts"
    if name.endswith("-DFlash2"):
        return "draft"
    # Preserve explicit types and task tags in catalog(). For loose SMB
    # folders, do not treat a checkpoint bundled with a LoRA as an adapter.
    weights = [f["name"] for f in files if f["name"].lower().endswith(_WEIGHT_FILES)]
    if _ADAPTER_MARKER.search(name) or (
        weights and all(_ADAPTER_MARKER.search(path) for path in weights)
    ):
        return "adapter"
    return "language"


def resolved(groups):
    runtimes = [m["id"] for m in groups if m["kind"] == "runtime"]
    for item in groups:
        name = item["id"]
        kind = item["kind"]
        family = None
        if kind in ("stt", "tts") and name in PACKAGES:
            family = "sherpa-onnx"
        if kind == "language":
            if name.endswith("-oQ4e-mtp"):
                family = "oMLX"
            elif name.startswith(("Qwen4-", "Inkling-")) and name.endswith(
                "-UD-Q4_K_M"
            ):
                family = "Splash"
            elif name.startswith("Muse-Glimmer-"):
                family = "llama.cpp"
        if item["runtimes"] is None:
            item["runtimes"] = []
            comfy = [k for k in runtimes if k.startswith("Runtime-ComfyUI-")]
            if kind in ("image", "video") and len(comfy) == 1:
                item["runtimes"] = comfy
            if family:
                prefix = "Runtime-" + family + "-"
                preferred = next(k for k in PACKAGES if k.startswith(prefix))
                available = next(
                    (k for k in runtimes if k.startswith(prefix)), preferred
                )
                item["runtimes"] = [preferred if preferred in runtimes else available]
        if item["draft"] is None:
            item["draft"] = (
                name.removesuffix("-UD-Q4_K_M") + "-DFlash2"
                if family == "Splash"
                else ""
            )
    return groups


def settings(data):
    out = {}
    if "kind" in data:
        if data["kind"] not in KINDS:
            raise ValueError("Unknown model type")
        out["kind"] = data["kind"]
    if "runtimes" in data:
        ids = data["runtimes"]
        if not isinstance(ids, list) or not all(
            isinstance(s, str) and "/" not in s and safe(s) for s in ids
        ):
            raise ValueError("Invalid runtime links")
        out["runtimes"] = list(dict.fromkeys(ids))
    if "draft" in data:
        draft = data["draft"]
        if not isinstance(draft, str) or "/" in draft:
            raise ValueError("Invalid draft")
        if draft:
            safe(draft)
        out["draft"] = draft
    return out


# Hub-compatible model downloads. These opaque IDs identify a local snapshot
# without reading GB of tensors during HEAD or implying upstream Git history.
def hub_token(*values):
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()[:40]


def blob_id(relative, stat):
    return hub_token(
        relative,
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )


def repo_alias(repo):
    parts = repo.split("/")
    return (
        len(parts) == 2
        and parts[0].lower() != "localface"
        and not repo.endswith(".git")
        and all(
            re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}", v)
            and not v.endswith((".", "-"))
            and "--" not in v
            and ".." not in v
            for v in parts
        )
    )


def add_hub_ids(items):
    counts = Counter(m["repo"] for m in items if m["kind"] != "runtime")
    for item in items:
        if item["kind"] == "runtime":
            continue
        name = item["id"]
        slug = (
            re.sub("[^a-zA-Z0-9_]+", "-", name).strip("-")[:72].rstrip("-") or "model"
        )
        local = "localface/" + slug + "-" + hub_token(name)[:10]
        repo = item["repo"]
        item["hub"] = {
            "id": repo if counts[repo] == 1 and repo_alias(repo) else local,
            "localId": local,
            "sha": hub_token(name, [f["oid"] for f in item["files"]]),
        }


def hub_card(item):
    # Only export public fields. The default language category alone gives no
    # indication whether the model generates, embeds or classifies text.
    tags = [t for t in item["tags"] if not t.lower().startswith("license:")]
    task_tags = {t.lower() for t in tags if t.lower() in PIPELINES}
    task = {"tts": "text-to-speech", "stt": "automatic-speech-recognition"}.get(
        item["kind"]
    )
    if not task and len(task_tags) == 1:
        task = next(iter(task_tags))
    fields = {}
    if task:
        fields["pipeline_tag"] = task
        tags.append(task)
    if item["license"]:
        fields["cardData"] = {"license": item["license"]}
        tags.append("license:" + item["license"].lower())
    fields["tags"] = list(dict.fromkeys(["localface", "local-snapshot", *tags]))
    return fields


def hub_model(item, repo):
    return dict(
        id=repo,
        modelId=repo,
        author=repo.split("/")[0],
        sha=item["hub"]["sha"],
        private=False,
        gated=False,
        disabled=False,
        usedStorage=item["size"],
        **hub_card(item),
        siblings=[
            dict(rfilename=f["name"], size=f["size"], blobId=f["oid"])
            for f in item["files"]
        ],
    )


def hub_tree(item):
    tree = {}
    for f in item["files"]:
        path = f["name"]
        tree[path] = dict(path=path, type="file", oid=f["oid"], size=f["size"])
        while "/" in path:
            path = path.rsplit("/", 1)[0]
            if path in tree:
                break
            tree[path] = dict(
                path=path,
                type="directory",
                oid=hub_token(item["hub"]["sha"], path),
                size=0,
            )
    return tree


def folder_files(folder):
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
                        oid=blob_id(rel, st),
                        url="/files/" + quote(rel),
                        modified=int(st.st_mtime),
                    )
                )
        except (OSError, ValueError):
            continue
    return files


def origin_fields(data):
    raw = data.get("originUrl", "")
    url = origins.clean(raw)
    if raw and not url:
        raise ValueError("Enter a public model or release link without credentials.")
    revision = data.get("originRevision", "")
    if revision and not (
        url.startswith("https://huggingface.co/")
        and isinstance(revision, str)
        and re.fullmatch("[0-9a-f]{40}", revision)
    ):
        raise ValueError("Use the full Hugging Face commit ID.")
    return dict(originUrl=url, originRevision=revision or "")


def backfill_origin(data):
    """Authenticated Studio reconciliation. Bind metadata to the current NAS file."""
    name = data.get("id")
    if not isinstance(name, str) or "/" in name:
        raise ValueError("Choose one model folder.")
    fields = origin_fields(data)
    if not fields["originUrl"]:
        raise ValueError("Provide the original model link.")
    with EDIT_LOCK:
        folder = safe(name)
        files = folder_files(folder)
        if not any(f["oid"] == data.get("oid") for f in files):
            raise ValueError("File changed. Refresh the NAS library and retry.")
        meta = read_card(folder)
        current = origins.source(dict(meta, id=name, files=files), PACKAGES)
        if current:
            return dict(ok=True, changed=False, originUrl=current)
        meta.update(fields)
        save_meta(folder, meta)
        return dict(ok=True, changed=True, **fields)


def deletion_token(folder, files):
    try:
        card = blob_id(".localface.json", (folder / ".localface.json").lstat())
    except FileNotFoundError:
        card = None
    return hub_token(blob_id(folder.name, folder.lstat()), card, [f["oid"] for f in files])


def catalog(query, filters=None):
    groups = []
    hashes = hash_index()
    for folder in sorted(ROOT.iterdir(), key=lambda p: p.name.lower()):
        if folder.name.startswith(".") or folder.is_symlink() or not folder.is_dir():
            continue
        files = folder_files(folder)
        try:
            meta = read_card(folder)
        except (OSError, ValueError, RecursionError):
            meta = {}
        try:
            opts = settings(meta)
        except (ValueError, TypeError, OSError):
            opts = {}
        item = dict(
            id=folder.name,
            kind=opts.get(
                "kind",
                generation_kind(meta.get("tags")) or classify(folder.name, files),
            ),
            runtimes=opts.get("runtimes"),
            draft=opts.get("draft"),
            files=files,
            size=sum(f["size"] for f in files),
            **{
                k: str(meta.get(k, ""))
                for k in ("title", "description", "repo", "revision")
            },
        )
        if isinstance(meta.get("civitai"), dict):
            try:
                item["civitai"] = source = civi_meta(meta["civitai"])
                version = source["versionId"]
                guide = saved_guide(guide_path(source["site"], version), version)
                if guide and guide["modelId"] == source["modelId"]:
                    source["guideLayout"] = guide["layout"]
                    source["exampleCount"] = len(guide["images"])
                    source["savedExamples"] = saved_examples(guide)
                    source["description"] = (
                        guide["model"]["description"] or source["description"]
                    )
                    source["versionNotes"] = (
                        guide["description"] or source["versionNotes"]
                    )
                    source["trainedWords"] = (
                        guide["trainedWords"] or source["trainedWords"]
                    )
            except (TypeError, KeyError, ValueError):
                pass
        elif "civiSource" in meta:
            try:
                item["civiSource"] = civi_reference(meta["civiSource"])
            except ValueError:
                pass
        item["fileHashes"] = {
            f["name"]: record[1]
            for f in files
            if (record := hashes.get(folder.name + "/" + f["name"]))
            and record[0] == f["oid"]
        }
        item["originUrl"] = origins.source(
            dict(item, originUrl=meta.get("originUrl", "")), PACKAGES
        )
        if not item["originUrl"]:
            item.update(origins.conversion(folder))
        if item["originUrl"].startswith("https://huggingface.co/"):
            rev = meta.get("originRevision") or item["revision"]
            if isinstance(rev, str) and re.fullmatch("[a-f0-9]{40}", rev):
                item["originRevision"] = rev
        item.update(offline_info(item))
        if item["kind"] in ("image", "video") and isinstance(meta.get("tags"), list):
            task = next(
                (
                    t.lower()
                    for t in meta["tags"]
                    if isinstance(t, str) and MEDIA_TASKS.get(t.lower()) == item["kind"]
                ),
                None,
            )
            if task:
                item["inputs"], item["outputs"] = PIPELINE_IO[task]
        item["savedFields"] = []
        for k in FIELDS:
            if k in meta:
                try:
                    item[k] = field(k, meta[k])
                    item["savedFields"].append(k)
                except ValueError:
                    pass
        if files:
            if item["kind"] != "runtime":
                try:
                    item["deleteToken"] = deletion_token(folder, files)
                except OSError:
                    pass  # The share changed during the scan.
            groups.append(item)
    add_hub_ids(groups)
    return [
        g
        for g in resolved(groups)
        if matches(g, filters or {}) and (not query or search_matches(g, query))
    ]


# Index private server state outside model folders. The SMB library is
# writable by users, so a plain sidecar is never evidence of a file digest.
HASH_LOCK = threading.Lock()
HASH_LIMIT = 64 * 1024**2


def hash_index():
    path = ROOT / ".localface-hashes"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > HASH_LIMIT:
            return {}
        with path.open("rb") as stream:
            signature, payload = stream.read(HASH_LIMIT + 1).split(b"\n", 1)
        if hmac.compare_digest(
            signature,
            hmac.digest(KEY.encode(), b"hashes:" + payload, "sha256").hex().encode(),
        ):
            return json.loads(payload)
    except (ValueError, OSError):
        pass
    return {}


def save_hashes(records):
    # Atomic replacement lets other threads read a consistent snapshot.
    # Cache failure must never turn a completed transfer into a failed one.
    if not records:
        return
    with HASH_LOCK:
        tmp = ROOT / (".localface-hashes-" + secrets.token_hex(12))
        try:
            index = hash_index()
            index.update(records)
            payload = json.dumps(index, separators=(",", ":")).encode()
            if len(payload) + 65 > HASH_LIMIT:
                return
            with tmp.open("xb") as stream:
                stream.write(
                    hmac.digest(KEY.encode(), b"hashes:" + payload, "sha256")
                    .hex()
                    .encode()
                    + b"\n"
                    + payload
                )
            tmp.replace(ROOT / ".localface-hashes")
        except OSError:
            pass
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def record_hash(records, folder, name, stream, digest):
    stream.flush()
    relative = folder + "/" + name
    records[relative] = [
        blob_id(relative, os.fstat(stream.fileno())),
        digest.hexdigest(),
    ]


# Deduplicate concurrent readers and expose only counters, never file paths.
HASH_PROGRESS = {}
HASH_READERS = [threading.Lock() for _ in range(64)]


READ_LOCK = threading.Lock()
READING = Counter()


@contextmanager
def reading(name):
    with READ_LOCK:
        READING[name] += 1
    try:
        yield
    finally:
        with READ_LOCK:
            READING.subtract([name])
            if not READING[name]:
                del READING[name]


def checksum(path, signature):
    with reading(path.relative_to(ROOT).parts[0]), HASH_READERS[hash(signature) % len(HASH_READERS)]:
        return _verified_checksum(path, signature)


@functools.lru_cache(maxsize=2048)
def _verified_checksum(path, signature):
    relative = path.relative_to(ROOT).as_posix()
    saved = hash_index().get(relative)
    if saved and saved[0] == signature:
        return saved[1]
    with path.open("rb") as f:
        if blob_id(relative, os.fstat(f.fileno())) != signature:
            raise ValueError("File changed before verification.")
        sha = hashlib.sha256()
        try:
            HASH_PROGRESS[signature] = 0
            while data := f.read(4 * 1024 * 1024):
                sha.update(data)
                HASH_PROGRESS[signature] = f.tell()
            if blob_id(relative, os.fstat(f.fileno())) != signature:
                raise ValueError("File changed during verification.")
            digest = sha.hexdigest()
            save_hashes({relative: [signature, digest]})
            return digest
        finally:
            HASH_PROGRESS.pop(signature, None)


checksum.cache_clear = _verified_checksum.cache_clear


CIVI = "https://civitai.com"
CIVI_SITES = (CIVI, "https://civitai.red")
CIVI_DIR = Path(__file__).resolve().parent
CIVI_ROUTE = re.compile(
    r"https://civitai\.(?:com|red)/api/(?:"
    r"trpc/image\.getGenerationData\?input=%7B%22json%22%3A%7B%22id%22%3A[1-9][0-9]{0,11}%7D%7D|"
    r"v1/images\?imageId=[1-9][0-9]{0,11}&withMeta=true&nsfw=X|v1/(?:models|model-versions)/[1-9][0-9]*|download/models/[1-9][0-9]*\?fileId=[1-9][0-9]*(?:&(?:type|format|size|fp)=(?:[a-zA-Z0-9._-]|%20){1,48}){0,4})"
)
CIVI_ACCESS = "Civitai requires public download access or an authorized API key for this site. Check Admin. Upload a file you have permission to use instead. Never paste credentials."
CIVI_LINK = "Paste a public Civitai model, version or download link without tokens or extra parameters."


def civi_origin(raw):
    host = urlsplit(raw).hostname
    if not host or "https://" + host.removeprefix("www.") not in CIVI_SITES:
        raise ValueError(CIVI_LINK)
    return "https://" + host.removeprefix("www.")


def civi_key(origin):
    if origin not in CIVI_SITES:
        raise ValueError(CIVI_LINK)
    path = CIVI_DIR / ("." + urlsplit(origin).hostname + ".key")
    try:
        with os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as f:
            st = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != os.getuid()
                or stat.S_IMODE(st.st_mode) != 0o400
                or st.st_nlink != 1
                or st.st_size > 1027
            ):
                return ""
            value = f.read(1028).removesuffix(b"\n")
            if re.fullmatch(rb"[A-Za-z0-9._~+/-]{8,1024}={0,2}", value):
                return value.decode("ascii")
    except OSError:
        pass
    return ""


def public_id(value):
    if type(value) is not int or not 0 < value < 2**53:
        raise ValueError("Invalid Civitai identifier")
    return value


def civi_source(raw):
    if (
        not isinstance(raw, str)
        or len(raw) > 2048
        or not re.fullmatch(r"https://(?:www\.)?civitai\.(?:com|red)/[^#\\\s]+", raw)
    ):
        raise ValueError(CIVI_LINK)
    u = urlsplit(raw)
    model = re.fullmatch(r"/models/([1-9]\d*)(?:/[^/]+)?/?", u.path)
    version = re.fullmatch(
        r"/(?:api/download/models|(?:api/v1/)?model-versions)/([1-9]\d*)/?", u.path
    )
    if not (model or version):
        raise ValueError(CIVI_LINK)
    args = parse_qs(u.query, keep_blank_values=True, max_num_fields=8)
    allowed = {"type", "format", "size", "fp", "fileId"}
    if model:
        allowed.add("modelVersionId")
    if any(
        k not in allowed
        or len(v) != 1
        or not re.fullmatch(r"[a-zA-Z0-9._ -]{1,48}", v[0])
        for k, v in args.items()
    ):
        raise ValueError(CIVI_LINK)
    params = {k: v[0] for k, v in args.items()}
    for key in ("modelVersionId", "fileId"):
        if key in params:
            if not params[key].isdigit():
                raise ValueError(CIVI_LINK)
            params[key] = public_id(int(params[key]))
    return (
        public_id(int(model[1])) if model else None,
        public_id(int(version[1])) if version else params.pop("modelVersionId", None),
        params,
    )


def civi_reference(raw):
    # A user-supplied link is a note, never evidence of origin. Keep IDs only.
    model, version, filters = civi_source(raw)
    origin = civi_origin(raw)
    if model:
        link = f"{origin}/models/{model}"
        if version:
            link += f"?modelVersionId={version}"
    else:
        link = f"{origin}/model-versions/{version}"
    if "fileId" in filters:
        link += ("&" if "?" in link else "?") + f"fileId={filters['fileId']}"
    return link


class CivitaiHTTPError(ValueError):
    def __init__(self, status, message, redirected=False):
        super().__init__(message)
        self.status = status
        self.source = "download host" if redirected else "Civitai"


def civi_api(endpoint, origin=CIVI):
    try:
        with upstream(origin + "/api/v1/" + endpoint, account=True) as response:
            result = json.loads(response.read(16 * 1024**2))
        if not isinstance(result, dict) or not result.get("id"):
            raise ValueError()
        return result
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if isinstance(exc, CivitaiHTTPError) or str(exc) == CIVI_ACCESS:
            raise
        raise ValueError(
            "Civitai model or version unavailable. Check the public link, access and network connection."
        ) from None


def civi_text(value, limit=120):
    if not isinstance(value, str) or "<" in value or ">" in value or "://" in value:
        return ""
    return "".join(c for c in value if c.isprintable()).strip()[:limit]


def civi_list(values):
    if not isinstance(values, list):
        return []
    return [word for item in values[:64] if (word := civi_text(item, 160))]


def creator_notes(value):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<[^>]*>", " ", html.unescape(value[:32000]))
    text = re.sub(r"https?://\S+", " ", text, flags=re.I)
    return " ".join(text.split())[:3000]


GUIDE_MEDIA = re.compile(
    r"https://(?:image|images|video|media|cdn|b2|blobs-b2)\.civitai\.(?:com|red)/[a-zA-Z0-9_.,=/%+-]{1,2048}"
)


class CreatorText(HTMLParser):
    """Keep typography only. No external embeds, attributes or executable markup."""

    tags = {
        "p",
        "br",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "strong",
        "b",
        "i",
        "em",
        "ul",
        "ol",
        "li",
        "code",
        "pre",
        "blockquote",
        "hr",
        "s",
        "u",
        "div",
    }

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "iframe", "svg", "object"):
            self.skip += 1
        elif not self.skip and tag in self.tags:
            self.parts.append("<" + tag + ">")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "iframe", "svg", "object"):
            self.skip = max(0, self.skip - 1)
        elif not self.skip and tag in self.tags and tag not in ("br", "hr"):
            self.parts.append("</" + tag + ">")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(
                html.escape(re.sub(r"https?://\S+", "", data, flags=re.I), quote=False)
            )


def typography(value):
    if not isinstance(value, str):
        return ""
    parser = CreatorText()
    try:
        parser.feed(value[:48000])
        parser.close()
    except (ValueError, AssertionError, RecursionError):
        return ""
    return "".join(parser.parts)[:64000]


def guide_fields(version, model):
    images = []
    for image in (version.get("images") or [])[:64]:
        if not isinstance(image, dict) or image.get("type") not in ("image", "video"):
            continue
        url = image.get("url")
        if isinstance(url, str) and GUIDE_MEDIA.fullmatch(url):
            images.append(dict(type=image["type"], url=url))
            if len(images) == 16:
                break
    return dict(
        id=public_id(version["id"]),
        modelId=public_id(version["modelId"]),
        layout=2,
        version=civi_text(version.get("version") or version.get("name")),
        creator=civi_text(
            version.get("creator") or (model.get("creator") or {}).get("username")
        ),
        modelText=typography(version.get("modelText", model.get("description"))),
        versionText=typography(version.get("versionText", version.get("description"))),
        model=dict(
            name=civi_text(model.get("name")),
            type=civi_text(model.get("type")),
            description=creator_notes(model.get("description")),
        ),
        description=creator_notes(version.get("description")),
        trainedWords=civi_list(version.get("trainedWords")),
        baseModel=civi_text(version.get("baseModel")),
        images=images,
    )


def guide_path(site, number):
    if site not in CIVI_SITES:
        raise ValueError(CIVI_LINK)
    return ROOT / ".localface-guides" / f"{site[8:]}-{public_id(number)}.json"


def saved_guide(path, number):
    try:
        if (
            path.parent.is_symlink()
            or path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > 1000000
        ):
            return None
        raw = json.loads(path.read_text())
        if raw["id"] == number:
            result = guide_fields(raw, raw["model"])
            if raw.get("layout") != 2:
                result["layout"] = 1
            return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    return None


GUIDE_LOCKS = [threading.Lock() for _ in range(64)]


def studio_guide(site, number, *, refresh=False):
    with GUIDE_LOCKS[hash((site, number)) % 64]:
        return load_guide(site, number, refresh)


def load_guide(site, number, refresh):
    path = guide_path(site, number)
    saved = saved_guide(path, number)
    try:
        if saved and saved.get("layout") == 2 and not refresh:
            return saved
        version = civi_api(f"model-versions/{number}", site)
        if version.get("id") != number:
            raise ValueError("Version changed.")
        mid = public_id(version["modelId"])
        model = civi_api(f"models/{mid}", site)
        if model.get("id") != mid:
            raise ValueError("Model changed.")
        result = guide_fields(version, model)
    except (OSError, ValueError):
        if saved:
            return dict(saved, offline=True)
        raise
    if path.parent.is_symlink():
        return dict(result, cacheError=True)
    try:
        path.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            stage = Path(tmp) / "guide"
            stage.write_text(json.dumps(result, ensure_ascii=False))
            stage.replace(path)
    except OSError:
        return dict(result, cacheError=True)
    return result


def guide_media_type(body, kind):
    if kind == "image":
        if body.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if body.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if body.startswith(b"RIFF") and body[8:12] == b"WEBP":
            return "image/webp"
    elif kind == "video":
        if body[4:8] == b"ftyp":
            return "video/mp4"
        if body.startswith(b"\x1aE\xdf\xa3"):
            return "video/webm"
    raise ValueError("Unsupported example format.")


MEDIA_LOCKS = [threading.Lock() for _ in range(64)]


def studio_guide_example(site, number, digest):
    with MEDIA_LOCKS[hash(str(digest)) % 64]:
        return read_guide_example(site, number, digest)


def read_guide_example(site, number, digest):
    # The digest selects a public link in this exact saved version. It is
    # never authorization by itself, even when another version cached the file.
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Choose an example from the saved guide.")
    path = guide_path(site, number)
    guide = saved_guide(path, number)
    row = next(
        (
            x
            for x in (guide or {}).get("images", [])
            if hashlib.sha256(x["url"].encode()).hexdigest() == digest
        ),
        None,
    )
    if not row:
        raise ValueError("Reopen the LoRA to refresh examples.")
    kind = row["type"]
    limit = (48 if kind == "video" else 16) * 1024**2
    target = path.parent / (digest + ".media")
    if target.is_symlink() or path.parent.is_symlink():
        raise ValueError("Check the shared example cache.")
    try:
        with os.fdopen(
            os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
                raise ValueError("Check the shared example cache.")
            body = f.read(limit + 1)
            if len(body) > limit:
                raise ValueError("Example exceeds the preview limit.")
            try:
                return body, guide_media_type(body, kind)
            except ValueError:
                pass  # Replace a damaged cache entry only after a validated fetch.
    except FileNotFoundError:
        pass
    with upstream(row["url"], guide_media=True) as response:
        length = response.getheader("Content-Length")
        if length is not None and not 0 < int(length) <= limit:
            raise ValueError("Example exceeds the preview limit.")
        body = response.read(limit + 1)
        if len(body) > limit or (length is not None and len(body) != int(length)):
            raise ValueError("Incomplete or oversized example.")
    mime = guide_media_type(body, kind)
    try:
        check_space(len(body))
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            stage = Path(tmp) / "media"
            with os.fdopen(
                os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as stream:
                stream.write(body)
            stage.replace(target)
    except (OSError, StorageError):
        pass  # A full or read-only share should not break a valid preview.
    return body, mime


# One sequential worker keeps media transfers out of the model download queue.
GUIDE_ACTIVE = False
GUIDE_QUEUE = queue.Queue(maxsize=4096)
GUIDE_PENDING = set()
GUIDE_GUARD = threading.Lock()


def queue_guide(site, version):
    if not GUIDE_ACTIVE:
        return
    key = (site, version)
    with GUIDE_GUARD:
        if key not in GUIDE_PENDING and not GUIDE_QUEUE.full():
            GUIDE_PENDING.add(key)
            GUIDE_QUEUE.put_nowait(key)


def cache_folder(folder):
    try:
        meta = civi_meta(read_card(folder).get("civitai", {}))
        queue_guide(meta["site"], meta["versionId"])
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        pass


def saved_examples(guide):
    count = 0
    for row in guide["images"]:
        digest = hashlib.sha256(row["url"].encode()).hexdigest()
        target = ROOT / ".localface-guides" / (digest + ".media")
        try:
            if (
                not target.is_symlink()
                and target.is_file()
                and target.stat().st_size > 0
            ):
                count += 1
        except OSError:
            pass
    return count


def cache_library():
    for folder in ROOT.iterdir():
        if (
            not folder.name.startswith(".")
            and not folder.is_symlink()
            and folder.is_dir()
        ):
            cache_folder(folder)
    while True:
        site, version = GUIDE_QUEUE.get()
        try:
            if not civi_key(site):
                continue
            guide = studio_guide(site, version)
            for row in guide["images"]:
                digest = hashlib.sha256(row["url"].encode()).hexdigest()
                target = guide_path(site, version).parent / (digest + ".media")
                if target.is_file() and target.stat().st_size:
                    continue
                try:
                    check_space(48 * 1024**2)
                    studio_guide_example(site, version, digest)
                except (ValueError, OSError, http.client.HTTPException):
                    continue
                finally:
                    time.sleep(0.25)
        except (
            ValueError,
            StorageError,
            OSError,
            http.client.HTTPException,
            KeyError,
            TypeError,
        ):
            pass
        finally:
            with GUIDE_GUARD:
                GUIDE_PENDING.discard((site, version))
            GUIDE_QUEUE.task_done()
            time.sleep(0.3)


def civi_meta(record):
    # Rebuild an allowlisted record when reading untrusted SMB sidecars too.
    model = public_id(record["modelId"])
    version = public_id(record["versionId"])
    site = record.get("site", CIVI)
    if site not in CIVI_SITES:
        raise ValueError(CIVI_LINK)
    result = dict(
        site=site,
        modelId=model,
        versionId=version,
        url=f"{site}/models/{model}?modelVersionId={version}",
        trainedWords=civi_list(record.get("trainedWords")),
    )
    for key in ("name", "creator", "version", "baseModel", "type", "license"):
        result[key] = civi_text(record.get(key))
    result["description"] = creator_notes(record.get("description"))
    result["versionNotes"] = creator_notes(record.get("versionNotes"))
    for key in ("allowNoCredit", "allowDerivatives", "allowDifferentLicense"):
        if isinstance(record.get(key), bool):
            result[key] = record[key]
    if isinstance(record.get("allowCommercialUse"), list):
        result["allowCommercialUse"] = civi_list(record["allowCommercialUse"])
    if "fileId" in record:
        result.update(
            fileId=public_id(record["fileId"]),
            filename=civi_text(record.get("filename"), 255),
        )
        if re.fullmatch("[a-f0-9]{64}", str(record.get("sha256"))):
            result["sha256"] = record["sha256"]
    return result


def civi_variant(file, version):
    """Retain the publisher's variant selectors without accepting a foreign URL."""
    try:
        raw = file.get("downloadUrl", "")
        _, number, params = civi_source(raw)
        if number != version or params.get("fileId", file["id"]) != file["id"]:
            return ""
        if urlsplit(raw).path.rstrip("/") != f"/api/download/models/{version}":
            return ""
        return "".join(
            "&" + k + "=" + quote(params[k], safe="")
            for k in ("type", "format", "size", "fp")
            if k in params
        )
    except (TypeError, ValueError, KeyError):
        return ""


def civi_lookup(raw, *, for_upload=False):
    model_id, version_id, params = civi_source(raw)
    site = civi_origin(raw)
    version = civi_api(f"model-versions/{version_id}", site) if version_id else None
    if not model_id:
        model_id = public_id(version["modelId"])
    model = civi_api(f"models/{model_id}", site)
    if model.get("id") != model_id or model.get("availability") != "Public":
        raise ValueError(CIVI_ACCESS)
    versions = [
        dict(
            id=public_id(v["id"]),
            name=civi_text(v.get("name")) or str(v["id"]),
            baseModel=civi_text(v.get("baseModel")),
        )
        for v in model["modelVersions"]
        if v.get("availability") == "Public"
    ]
    if not versions:
        raise ValueError(CIVI_ACCESS)
    if not version_id:
        version_id = versions[0]["id"]
        version = civi_api(f"model-versions/{version_id}", site)
    if (
        version_id not in {v["id"] for v in versions}
        or version.get("id") != version_id
        or version.get("modelId") != model_id
    ):
        raise ValueError(
            "Civitai version is unavailable for this model. Check the link."
        )
    if (
        version.get("status") != "Published"
        or version.get("availability", "Public") != "Public"
    ):
        raise ValueError(CIVI_ACCESS)
    gated = bool(version.get("paidAccess")) or version.get("usageControl") not in (
        None,
        "Download",
    )
    if gated and not for_upload:
        raise ValueError(CIVI_ACCESS)
    files = []
    for f in version["files"]:
        if f.get("type") not in ("Model", "Diffusion Model"):
            continue
        file_id = public_id(f["id"])
        fields = {**(f.get("metadata") or {}), "fileId": file_id, "type": f["type"]}
        if any(
            str(fields.get(key) or "").casefold() != str(val).casefold()
            for key, val in params.items()
        ):
            continue
        name = f["name"]
        if (
            not isinstance(name, str)
            or "/" in name
            or not name
            or civi_text(name, 255) != name
        ):
            continue
        safe(name)
        digest = (f.get("hashes") or {}).get("SHA256")
        size = f.get("sizeKB")
        if (
            not isinstance(digest, str)
            or not re.fullmatch("[A-Fa-f0-9]{64}", digest)
            or type(size) not in (float, int)
            or not 0 < size < 2**43
        ):
            continue
        if any(
            str(f.get(k, "")).lower() in ("danger", "infected", "malicious", "error")
            for k in ("pickleScanResult", "virusScanResult")
        ):
            continue
        files.append(
            dict(
                id=file_id,
                name=name,
                size=round(size * 1024),
                sha256=digest.lower(),
                format=civi_text(fields.get("format")),
                fp=civi_text(fields.get("fp")),
                variant=civi_text(fields.get("size")),
                selectors=civi_variant(f, version_id),
            )
        )
    if not files or len(files) != len({f["id"] for f in files}):
        raise ValueError(
            "No matching Civitai model file with a public size and SHA-256. Check the file or version."
        )
    provenance = civi_meta(
        {
            **model,
            "site": site,
            "modelId": model_id,
            "versionId": version_id,
            "version": version.get("name"),
            "creator": (model.get("creator") or {}).get("username"),
            "baseModel": version.get("baseModel"),
            "trainedWords": version.get("trainedWords"),
            "versionNotes": version.get("description"),
            "license": version.get("license") or model.get("license"),
        }
    )
    resource = provenance["type"].lower()
    base = provenance["baseModel"].lower()
    adapter = resource in ADAPTER_TAGS or resource in (
        "hypernetwork",
        "textualinversion",
        "poses",
        "vae",
        "embedding",
    )
    video = bool(
        re.match(
            r"^(wan|hunyuan video|hunyuanvideo|ltxv?|cogvideo|mochi|stable video|svd|animatediff|hunyuan-video)(?:[\s.0-9-]|$)",
            base,
        )
    )
    kind = (
        "adapter"
        if adapter
        else ("video" if video else "image")
        if resource == "checkpoint"
        else "other"
    )
    tags = [
        "Civitai",
        provenance["type"],
        provenance["baseModel"],
        *civi_list(model.get("tags")),
    ]
    metadata = dict(
        tags=field(
            "tags",
            [tag for tag in tags if tag and len(tag) <= 80 and "," not in tag][:32],
        )
    )
    if provenance["license"]:
        metadata["license"] = provenance["license"]
    if kind in ("image", "video"):
        metadata.update(inputs=["text"], outputs=[kind])
    result = dict(civitai=provenance, kind=kind, files=files, metadata=metadata)
    if gated:
        result["uploadOnly"] = True
    revision = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return dict(**result, revision=revision, versions=versions)


def civi_selection(data, *, for_upload=False):
    info = civi_lookup(data["civitai"], for_upload=for_upload)
    if info["revision"] != data.get("revision"):
        raise ValueError("Civitai version or file changed. Paste the link again.")
    file_id = public_id(data.get("fileId"))
    file = next((f for f in info["files"] if f["id"] == file_id), None)
    if not file:
        raise ValueError("The chosen Civitai file isn't available for this version.")
    source = dict(
        **info["civitai"], fileId=file_id, filename=file["name"], sha256=file["sha256"]
    )
    return info, file, source


def upstream(url, *, official=False, account=False, guide_media=False):
    # Only constructed Civitai fetches opt in. Never infer authorization from a URL.
    key = ""
    if account:
        if official or not CIVI_ROUTE.fullmatch(url):
            raise ValueError(CIVI_LINK)
        key = civi_key(civi_origin(url))
    civitai = url.startswith(tuple(site + "/" for site in CIVI_SITES))
    # Connect to the checked public address, retaining TLS hostname verification.
    for hop in range(8):
        if guide_media and (account or not GUIDE_MEDIA.fullmatch(url)):
            raise ValueError("The example must use a public Civitai media link.")
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username
            or u.password
            or u.port not in (443, None)
        ):
            raise ValueError("Use a public HTTPS link on port 443")
        if official and u.hostname not in (
            "api.github.com",
            "github.com",
            "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
        ):
            raise ValueError("Unexpected release redirect.")
        if (
            civitai
            and u.hostname.endswith(("civitai.com", "civitai.red"))
            and u.path.startswith(("/login", "/auth", "/api/auth"))
        ):
            raise ValueError(CIVI_ACCESS)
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
        headers = {"User-Agent": "LocalFace/1", "Connection": "close"}
        if key and hop == 0:
            headers["Authorization"] = "Bearer " + key
        conn.request(
            "GET",
            u.path + ("?" + u.query if u.query else "") or "/",
            headers=headers,
        )
        res = conn.getresponse()
        if res.status == 200:
            return res
        if civitai and res.status in (401, 402, 403, 451):
            res.close()
            raise CivitaiHTTPError(res.status, CIVI_ACCESS, hop > 0)
        location = res.getheader("Location")
        res.close()
        if res.status not in (301, 302, 303, 307, 308) or not location:
            if civitai:
                raise CivitaiHTTPError(
                    res.status, "The file or version request failed.", hop > 0
                )
            raise ValueError(
                f"Upstream HTTP {res.status}. Check the public URL or repository."
            )
        if key and key in unquote(location):
            raise ValueError(CIVI_ACCESS)
        url = urljoin(url, location)
    raise ValueError("Too many redirects")


def hub_route(data):
    import hub_access

    return hub_access.Route(
        data.get("vpn", "off"), data.get("hfAccount", False), nas=True
    )


def lookup(repo, route=None):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or any(
        x.startswith(".") for x in repo.split("/")
    ):
        raise ValueError("Use owner/model")
    with (route.get if route else upstream)(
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
    return dict(
        repo=repo,
        revision=data["sha"],
        files=files,
        metadata=hub_info(data, repo),
        gated=bool(data.get("gated")),
        license=str((data.get("cardData") or {}).get("license") or "")[:120],
    )


def save_meta(folder, meta):
    tmp = folder / (".meta-" + secrets.token_hex(8))
    payload = json.dumps(meta)
    if len(payload) >= CARD_LIMIT:
        raise ValueError("Metadata is too large")
    with tmp.open("x") as f:
        f.write(payload)
    tmp.replace(folder / ".localface.json")


RESERVE = 64 * 1024**2
RECHECK = 16 * 1024**2


class StorageError(ValueError):
    pass


def check_space(size):
    if type(size) is not int or not 0 <= size <= 2**63 - 1:
        raise ValueError("Invalid transfer size")
    needed = size + RESERVE
    try:
        available = shutil.disk_usage(ROOT).free
    except OSError as exc:
        raise StorageError(
            "Cannot check available storage. Check the models share and retry."
        ) from exc
    if available < needed:
        raise StorageError(
            f"Not enough space. Need {(needed + 1024**2 - 1) // 1024**2:,} MiB including a 64 MiB reserve, "
            f"{available // 1024**2:,} MiB available. Free space or select fewer files."
        )
    return {"needed": needed, "available": available}


class TransferSpace:
    """Track remaining known bytes and bound writes between filesystem checks."""

    def __init__(self, total):
        self.remaining = total
        self.refresh()

    def refresh(self):
        report = check_space(self.remaining)
        self.budget = min(RECHECK, report["available"] - RESERVE)
        self.deadline = time.monotonic() + 5

    def write(self, out, chunk, unknown=False):
        count = len(chunk)
        if unknown:
            # Unknown streams must leave room for the rest of the selection.
            self.remaining += count
        if count > self.budget or time.monotonic() >= self.deadline or unknown:
            self.refresh()
        out.write(chunk)
        self.remaining -= count
        self.budget -= count


DISK_FULL = "Storage is full. Free space on the destination disk or pool and check the share’s allocation settings."


def disk_full(error):
    return isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)


def download(data, *, release=None):
    global TASK
    try:
        folder = safe(data["id"])
        repo = data.get("repo", "")
        provenance = {}
        route = None
        if "civitai" in data:
            info, file, source = civi_selection(data)
            provenance = dict(civitai=source)
            files = [
                dict(
                    **file,
                    url=f"{source['site']}/api/download/models/{source['versionId']}?fileId={file['id']}{file.get('selectors', '')}",
                )
            ]
        elif repo:
            route = hub_route(data) if data.get("hubRoute") else None
            info = lookup(repo, route) if route else lookup(repo)
            if info.get("gated") and (not route or not route.account):
                raise ValueError(
                    "Access to this repository requires Hugging Face login and approval."
                )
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
            for package in PACKAGES.values():
                if package["url"] == data["url"] and package["sha"] == data.get(
                    "sha256"
                ):
                    files[0]["size"] = package["size"]
                    break
        if release:
            files[0]["size"] = release["size"]
        if folder.exists():
            raise ValueError("Folder already exists. Choose another name.")
        space = TransferSpace(sum(f.get("size") or 0 for f in files))
        stage = ROOT / (".localface-import-" + secrets.token_hex(12))
        stage.mkdir()
        records = {}
        try:
            for i, f in enumerate(files):
                safe(f["name"])
                target = stage / f["name"]
                target.parent.mkdir(parents=True, exist_ok=True)
                with (
                    (
                        upstream(f["url"], official=True)
                        if release
                        else upstream(f["url"], account=True)
                        if provenance
                        else route.get(f["url"])
                        if route
                        else upstream(f["url"])
                    ) as response,
                    ExitStack() as stack,
                ):
                    if provenance and response.getheader(
                        "Content-Type", ""
                    ).lower().startswith(("text/", "application/json")):
                        raise ValueError(CIVI_ACCESS)
                    if response.getheader("Content-Type", "").startswith("text/html"):
                        raise ValueError(
                            "This URL returned a web page. Use a direct file link."
                        )
                    known = f.get("size") or 0
                    total = int(response.getheader("Content-Length") or known)
                    if total < 0 or (known and total != known):
                        raise ValueError(
                            "Source size changed. Check the file and retry."
                        )
                    space.remaining += total - known
                    space.refresh()
                    out = stack.enter_context(target.open("xb"))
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
                        if total and out.tell() + len(chunk) > total:
                            raise ValueError("File exceeds declared size")
                        space.write(out, chunk, unknown=not total)
                        sha.update(chunk)
                        TASK["done"] += len(chunk)
                    if (
                        not out.tell()
                        or (total and out.tell() != total)
                        or (f.get("size") and f["size"] != out.tell())
                    ):
                        raise ValueError("Incomplete file")
                    if f.get("sha256") and sha.hexdigest() != f["sha256"].lower():
                        raise ValueError(
                            f"Checksum mismatch for {f['name']}. Expected SHA-256 "
                            f"{f['sha256'][:16].lower()}…, received {sha.hexdigest()[:16]}…. "
                            "The download was discarded. Refresh the source and verify the selected file before retrying."
                        )
                    record_hash(records, folder.name, f["name"], out, sha)
            space.refresh()
            options = settings(data)
            if provenance:
                options.setdefault("kind", info["kind"])
            if repo and "kind" not in options:
                media = generation_kind(info.get("metadata", {}).get("tags"))
                if media:
                    options["kind"] = media
            origin = origins.source(
                dict(id=data["id"], repo=repo, files=files, **provenance), PACKAGES
            ) or origins.clean(data.get("url", ""))
            save_meta(
                stage,
                dict(
                    originUrl=origin,
                    repo=repo,
                    revision=info["revision"] if repo else "",
                    **options,
                    **provenance,
                    **{
                        **(info.get("metadata", {}) if repo or provenance else {}),
                        **model_info(data),
                    },
                ),
            )
            if folder.exists():
                raise ValueError("Destination appeared during import")
            if release:
                try:
                    mark_download(stage, data["id"], release)
                except (ValueError, OSError):
                    # An untracked download is always retained.
                    pass
            stage.rename(folder)
            cache_folder(folder)
            save_hashes(records)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        if not release:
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
        TASK = dict(state="error", message=DISK_FULL if disk_full(e) else message)
        if "civitai" in data and not disk_full(e):
            try:
                TASK["civiRetry"] = civi_reference(data["civitai"])
                TASK["fileId"] = public_id(data["fileId"])
            except (KeyError, ValueError):
                pass
    finally:
        if not release:
            LOCK.release()


# The share may be editable over SMB. Only signed state can enable scheduled
# network access. No URLs, filenames or digests are taken from this state.
# The share is also editable over SMB. Separate signed state lets a broken
# pairing file disable cleanup without interrupting downloads.
POLICY_LOCK = threading.RLock()
REPORT_MODES = ("chat", "vision", "stt", "tts", "image", "video")
POLICY_FILE = ".localface-retention"


def signed_record(data, context):
    payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return (
        hmac.digest(KEY.encode(), context + payload, "sha256").hex().encode()
        + b"\n"
        + payload
    )


def load_policy():
    path = ROOT / POLICY_FILE
    try:
        if path.is_symlink():
            raise ValueError()
        if not path.exists():
            return dict(keep=2, devices={}, managed={})
        if not path.is_file() or path.stat().st_size > 4 * 1024**2:
            raise ValueError()
        blob = path.read_bytes()
        data = json.loads(blob.split(b"\n", 1)[1])
        if hmac.compare_digest(signed_record(data, b"retention:"), blob):
            return data
    except (OSError, ValueError, TypeError, IndexError, RecursionError):
        pass
    raise ValueError(
        "Retention state could not be verified. Cleanup paused. Check the share and admin key."
    )


def store_policy(policy):
    data = signed_record(policy, b"retention:")
    if len(data) > 4 * 1024**2:
        raise ValueError("Retention state is full. Cleanup paused.")
    tmp = ROOT / (".localface-policy-" + secrets.token_hex(12))
    try:
        with tmp.open("xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        tmp.replace(ROOT / POLICY_FILE)
    except OSError as exc:
        raise ValueError(
            "Cannot save runtime policy. Check the share permissions and space."
        ) from exc
    finally:
        tmp.unlink(missing_ok=True)


def device_action(action, data):
    with POLICY_LOCK:
        policy = load_policy()
        devices = policy["devices"]
        if action == "runtime-pair":
            name = data.get("name", "Studio")
            if (
                not isinstance(name, str)
                or not name.strip()
                or not name.isprintable()
                or len(name) > 48
                or set(data) - {"name"}
            ):
                raise ValueError("Choose a short device label.")
            if len(devices) >= 16:
                raise ValueError("Remove an unused pairing first.")
            token = "lf_rt_" + secrets.token_urlsafe(32)
            device = secrets.token_hex(12)
            devices[device] = dict(
                name=name,
                digest=hashlib.sha256(token.encode()).hexdigest(),
                last=0,
                seq=0,
                working={},
            )
            store_policy(policy)
            return dict(token=token, device=device)
        if action == "runtime-revoke":
            if data.get("device") not in devices:
                raise ValueError("Pairing not found.")
            del devices[data["device"]]
            store_policy(policy)
        return dict(
            devices=[
                dict(device=key, name=value["name"], last=value["last"])
                for key, value in devices.items()
            ]
        )


def accept_report(token, data):
    if not re.fullmatch(r"lf_rt_[a-zA-Z0-9_-]{43}", token):
        raise PermissionError()
    with POLICY_LOCK:
        state = load_policy()
        digest = hashlib.sha256(token.encode()).hexdigest()
        match = next(
            (
                (key, device)
                for key, device in state["devices"].items()
                if hmac.compare_digest(device["digest"], digest)
            ),
            None,
        )
        if not match:
            raise PermissionError()
        key, device = match
        if (
            not isinstance(data, dict)
            or set(data) != {"seq", "results"}
            or type(data["seq"]) is not int
            or not 1 <= data["seq"] < 2**53
            or not isinstance(data["results"], list)
            or not 1 <= len(data["results"]) <= 64
        ):
            raise ValueError(
                "Send one to 64 successful runtime records and a sequence number."
            )
        fingerprint = hashlib.sha256(
            json.dumps(data, sort_keys=True).encode()
        ).hexdigest()
        ack = dict(
            ok=True,
            device=key,
            keep=state["keep"],
            seq=data["seq"],
            ignored=device.get("ignored", 0),
        )
        if data["seq"] <= device["seq"]:
            if device.get("receipt") == fingerprint:
                return ack
            raise ValueError("Stale Studio report. Send the latest successful runs.")
        ignored = 0
        for row in data["results"]:
            if (
                not isinstance(row, dict)
                or set(row) != {"mode", "id", "sha"}
                or row["mode"] not in REPORT_MODES
            ):
                raise ValueError(
                    "Send successful runtime identifiers, tasks and checksums only."
                )
            name = row["id"]
            family, _ = releases.identify(name)
            known = (
                PACKAGES.get(name)
                or state["managed"].get(name)
                or next(
                    (
                        r
                        for r in UPDATES["results"]
                        if r.get("id") == name and not r.get("skipped")
                    ),
                    None,
                )
            )
            if not isinstance(row["sha"], str) or not re.fullmatch(
                "[a-f0-9]{64}", row["sha"]
            ):
                raise ValueError("Invalid runtime checksum.")
            if not known:
                ignored += 1
                continue
            if known["sha"] != row["sha"]:
                raise ValueError(
                    "Unknown runtime or checksum. Check releases on LocalFace first."
                )
            task = family + "/" + row["mode"]
            history = device["working"].get(task, [])
            device["working"][task] = ([row] + [r for r in history if r["id"] != name])[
                :2
            ]
        if ignored < len(data["results"]):
            device["last"] = int(time.time())
        device.update(seq=data["seq"], receipt=fingerprint, ignored=ignored)
        ack.update(ignored=ignored)
        store_policy(state)
        return ack


def mark_download(stage, name, spec):
    # Capture the exact files before publication. No retroactive ownership
    # based on a matching folder name, even for an identical manual import.
    stats = managed_stats(stage, spec["name"])
    with POLICY_LOCK:
        state = load_policy()
        state["managed"][name] = dict(file=spec["name"], sha=spec["sha"], stats=stats)
        store_policy(state)


def managed_stats(folder, filename):
    if folder.is_symlink() or set(os.listdir(folder)) != {filename, ".localface.json"}:
        raise ValueError("Runtime folder changed.")
    entries = []
    for path in (folder / filename, folder / ".localface.json"):
        st = path.lstat()
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or (path.name == ".localface.json" and st.st_size >= CARD_LIMIT)
        ):
            raise ValueError("Unexpected runtime file.")
        entries.append([st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns])
    entries.append(
        hashlib.sha256((folder / ".localface.json").read_bytes()).hexdigest()
    )
    return entries


def references():
    groups = []
    for folder in sorted(ROOT.iterdir(), key=lambda p: p.name.lower()):
        if folder.name.startswith(".") or folder.is_symlink() or not folder.is_dir():
            continue
        meta = read_card(folder)
        opts = settings(meta)
        groups.append(
            dict(
                id=folder.name,
                kind=opts.get(
                    "kind", generation_kind(meta.get("tags")) or classify(folder.name)
                ),
                runtimes=opts.get("runtimes"),
                draft=opts.get("draft"),
            )
        )
    return {
        link for item in resolved(groups) for link in [*item["runtimes"], item["draft"]]
    }


class DeleteConflict(ValueError):
    pass


CHANGED = "The NAS folder changed. Refresh and review its files before deleting."
UNEXPECTED = "Check the folder on the NAS for hidden, linked or unexpected entries."


def checked_tree(fd, tree, device, *, remove=False):
    """Only descend through pinned directories and unlink the reviewed file identities."""
    if set(os.listdir(fd)) != set(tree):
        raise DeleteConflict(UNEXPECTED)
    for name, entry in tree.items():
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if st.st_dev != device:
            raise DeleteConflict(UNEXPECTED)
        if isinstance(entry, dict):
            child = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                checked_tree(child, entry, device, remove=remove)
            finally:
                os.close(child)
            if remove:
                os.rmdir(name, dir_fd=fd)
        else:
            relative, oid = entry
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise DeleteConflict(UNEXPECTED)
            if blob_id(relative, st) != oid:
                raise DeleteConflict(CHANGED)
            if remove:
                os.unlink(name, dir_fd=fd)


def delete_model(data):
    if not isinstance(data, dict) or set(data) != {"id", "deleteToken"}:
        raise ValueError("Confirm one NAS model folder.")
    name, token = data["id"], data["deleteToken"]
    if not isinstance(name, str) or "/" in name or not isinstance(token, str) or not token:
        raise ValueError("Confirm one NAS model folder.")
    folder = safe(name)
    if not LOCK.acquire(False):
        raise DeleteConflict("Wait for the current transfer or update to finish.")
    try:
        with EDIT_LOCK, READ_LOCK:
            if READING[name]:
                raise DeleteConflict("Wait for this model’s download or verification to finish.")
            models = catalog("")
            model = next((m for m in models if m["id"] == name), None)
            if not model or model.get("deleteToken") != token:
                raise DeleteConflict(CHANGED)
            if name in references() or any(
                name in m["runtimes"] or m["draft"] == name for m in models
            ):
                raise DeleteConflict("Unlink this folder from other models first.")
            tree = {}
            for file in model["files"]:
                node = tree
                *parts, leaf = file["name"].split("/")
                for part in parts:
                    node = node.setdefault(part, {})
                node[leaf] = (name + "/" + file["name"], file["oid"])
            card = folder / ".localface.json"
            if card.exists():
                tree[card.name] = (card.name, blob_id(card.name, card.lstat()))
            if deletion_token(folder, model["files"]) != token:
                raise DeleteConflict(CHANGED)
            fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                original = os.fstat(fd)
                if original.st_dev != ROOT.stat().st_dev:
                    raise DeleteConflict(UNEXPECTED)
                checked_tree(fd, tree, original.st_dev)
                # Isolate from new clients and validate again before the first unlink.
                stage = ROOT / (".localface-delete-" + secrets.token_hex(12))
                folder.rename(stage)
                try:
                    if not os.path.samestat(original, stage.lstat()):
                        raise DeleteConflict(CHANGED)
                    checked_tree(fd, tree, original.st_dev)
                    checked_tree(fd, tree, original.st_dev, remove=True)
                    stage.rmdir()
                finally:
                    if os.path.lexists(stage) and not os.path.lexists(folder):
                        stage.rename(folder)
            finally:
                os.close(fd)
            return {"deleted": name}
    except OSError:
        raise DeleteConflict("Deletion interrupted. Check NAS files and permissions before retrying.")
    finally:
        LOCK.release()


def retire(name, record):
    # Move the folder out of the public namespace before hashing. Never
    # recursively delete an SMB folder or remove an unexpected entry.
    folder = safe(name)
    file = record["file"]
    if managed_stats(folder, file) != record["stats"]:
        return False
    quarantine = ROOT / (".localface-retire-" + secrets.token_hex(12))
    folder.rename(quarantine)
    try:
        if managed_stats(quarantine, file) != record["stats"]:
            return False
        with (quarantine / file).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != record["sha"]:
                return False
        if name in references() or managed_stats(quarantine, file) != record["stats"]:
            return False
        descriptor = os.open(quarantine, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for index, child in enumerate((file, ".localface.json")):
                st = os.stat(child, dir_fd=descriptor, follow_symlinks=False)
                if [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns] != record[
                    "stats"
                ][index]:
                    return False
                os.unlink(child, dir_fd=descriptor)
        finally:
            os.close(descriptor)
        quarantine.rmdir()
        return True
    finally:
        if quarantine.exists() and not folder.exists():
            quarantine.rename(folder)


def rotate(family, latest):
    with POLICY_LOCK, EDIT_LOCK:
        state = load_policy()
        devices = state["devices"].values()
        if not devices or any(not d["last"] for d in devices):
            return 0
        managed = state["managed"]
        # Never rely on a manually supplied or replaced newest folder as a
        # recovery point for deleting earlier packages.
        if latest not in managed:
            return 0
        newest = managed[latest]

        def available():
            return managed_stats(safe(latest), newest["file"]) == newest["stats"]

        if not available():
            return 0
        candidates = [
            name
            for name in managed
            if name not in PACKAGES
            and name.startswith("Runtime-" + family + "-")
            and releases.newer(latest, name)
            and (ROOT / name).is_dir()
        ]
        keep = state["keep"]
        protected = references()
        for device in devices:
            histories = [
                history
                for task, history in device["working"].items()
                if task.startswith(family + "/")
            ]
            if not histories:

                def order(name):
                    return tuple(
                        map(
                            int, releases.identify(name)[1].removeprefix("b").split(".")
                        )
                    )

                protected.update(sorted(candidates, key=order, reverse=True)[:keep])
            for history in histories:
                protected.update(row["id"] for row in history[:keep])
        count = 0
        for name in candidates:
            if name in protected:
                continue
            if not available():
                break
            try:
                if retire(name, managed[name]):
                    count += 1
                    del managed[name]
            except (OSError, ValueError):
                continue
        if count:
            store_policy(state)
        return count


UPDATE_MUTEX = threading.RLock()
UPDATES = dict(enabled=False, checked=0, results=[], running=False)


def read_updates():
    try:
        path = ROOT / ".localface-updates"
        if path.is_symlink() or not path.is_file():
            return {}
        with path.open("rb") as f:
            signature, payload = f.read(65536).split(b"\n", 1)
        if hmac.compare_digest(
            signature,
            hmac.digest(KEY.encode(), b"updates:" + payload, "sha256").hex().encode(),
        ):
            return json.loads(payload)
    except (OSError, ValueError):
        pass
    return {}


def save_updates(**changes):
    with UPDATE_MUTEX:
        info = {**UPDATES, **changes}
        payload = json.dumps(
            {k: info[k] for k in ("enabled", "checked", "results")}
        ).encode()
        tmp = ROOT / (".localface-settings-" + secrets.token_hex(12))
        try:
            with tmp.open("xb") as f:
                f.write(
                    hmac.digest(KEY.encode(), b"updates:" + payload, "sha256")
                    .hex()
                    .encode()
                    + b"\n"
                    + payload
                )
            tmp.replace(ROOT / ".localface-updates")
        except OSError as exc:
            raise ValueError(
                "Cannot save update settings. Check the share’s permissions and free space."
            ) from exc
        finally:
            tmp.unlink(missing_ok=True)
        UPDATES.update(changes)
        UPDATES.pop("warning", None)


def update_status():
    with UPDATE_MUTEX:
        result = dict(UPDATES, keep=2, paired=0)
    try:
        with POLICY_LOCK:
            policy = load_policy()
            result.update(keep=policy["keep"], paired=len(policy["devices"]))
    except ValueError as exc:
        result.update(warning=str(exc))
    return result


def check_family(family, result):
    with upstream(releases.api_url(family), official=True) as response:
        payload = response.read(8 * 1024**2 + 1)
    if len(payload) > 8 * 1024**2:
        raise ValueError("Release feed exceeds 8 MiB.")
    name, spec = releases.package(family, json.loads(payload))
    result.update(id=name, size=spec["size"], sha=spec["sha"], url=spec["url"])
    prefix = f"Runtime-{family}-"
    base = next(k for k in PACKAGES if k.startswith(prefix))
    if not releases.newer(name, base):
        return "No newer stable package."
    if safe(name).exists():
        path = safe(name + "/" + spec["name"])
        if not path.is_file() or path.stat().st_size != spec["size"]:
            raise ValueError("Folder conflict. Existing files left untouched.")
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != spec["sha"]:
                raise ValueError(
                    "Checksum mismatch in existing folder. Review it on the share."
                )
        return "Already saved · SHA-256 verified."
    data = dict(
        id=name,
        filename=spec["name"],
        url=spec["url"],
        sha256=spec["sha"],
        kind="runtime",
    )
    download(data, release=spec)
    if TASK["state"] == "error":
        raise ValueError(TASK["message"])
    return "Saved · SHA-256 verified."


def run_updates():
    global TASK
    results = []
    try:
        for family in releases.REPOS:
            TASK = dict(state="checking", file=family)
            result = dict(family=family)
            try:
                result["message"] = check_family(family, result)
                if releases.newer(
                    result["id"],
                    next(
                        k for k in PACKAGES if k.startswith("Runtime-" + family + "-")
                    ),
                ):
                    try:
                        removed = rotate(family, result["id"])
                        if removed:
                            result["message"] += f" Retired {removed} older update(s)."
                    except Exception:
                        result["message"] += (
                            " Cleanup paused. Check metadata and retention settings."
                        )
            except Exception as exc:
                result["message"] = (
                    str(exc)
                    if isinstance(exc, ValueError)
                    else "Cannot read official release. Retry later."
                )
                result["skipped"] = True
            results.append(result)
        results.append(
            dict(
                family="ComfyUI Desktop",
                message="Manual only. No supported GitHub digest feed.",
            )
        )
        try:
            save_updates(checked=int(time.time()), results=results)
        except ValueError as exc:
            UPDATES.update(warning=str(exc), results=results, checked=int(time.time()))
    finally:
        TASK = {"state": "idle"}
        UPDATES["running"] = False
        LOCK.release()


def start_updates(scheduled=False):
    global TASK
    with UPDATE_MUTEX:
        if scheduled and (
            not UPDATES["enabled"] or time.time() - UPDATES["checked"] < 86400
        ):
            return False
        if not LOCK.acquire(False):
            return False
        UPDATES["running"] = True
        TASK = {"state": "checking"}
        try:
            threading.Thread(target=run_updates, daemon=True).start()
        except RuntimeError:
            TASK = {"state": "idle"}
            UPDATES["running"] = False
            LOCK.release()
            raise
        return True


def schedule():
    while True:
        time.sleep(60)
        start_updates(scheduled=True)


def speech_steps(model):
    name = model["id"]
    package = PACKAGES.get(name)
    if (
        not package
        or not name.startswith(("TTS-", "STT-"))
        or not any(f["name"] == package["name"] for f in model["files"])
    ):
        return ["Refer to the speech model's instructions to configure this runtime."]
    steps = [
        "tar -xf " + shlex.quote("./" + name + "/" + package["name"]),
        "bin=./sherpa-onnx-v1.13.8-osx-arm64-shared/bin",
    ]
    if name.startswith("STT-"):
        return steps + [
            "Place a mono 16 kHz PCM WAV named input.wav in this folder. Change en to de for German.",
            "w=./sherpa-onnx-whisper-turbo",
            '"$bin/sherpa-onnx-offline" --num-threads=2 --whisper-language=en --whisper-encoder="$w/turbo-encoder.int8.onnx" --whisper-decoder="$w/turbo-decoder.int8.onnx" --tokens="$w/turbo-tokens.txt" input.wav',
        ]
    voice = name.removeprefix("TTS-Piper-")
    phrase = "Guten Morgen." if voice.startswith("de") else "Good morning."
    return steps + [
        "v=./vits-piper-" + voice,
        f'"$bin/sherpa-onnx-offline-tts" --num-threads=2 --vits-model="$v/{voice}.onnx" --vits-tokens="$v/tokens.txt" --vits-data-dir="$v/espeak-ng-data" --output-filename=voice.wav "{phrase}"',
        "afplay voice.wav",
    ]


def splash_steps(model, draft, weights):
    names = {f["name"] for f in draft["files"]} if draft else set()
    if "config.json" not in names or not any(
        n.endswith(".safetensors") and n != "mask_embedding.safetensors" for n in names
    ):
        return [
            "Include the matching DFlash2 draft with config.json and all weight shards before running Splash."
        ]

    def absolute(item, path=""):
        return '"$PWD"/' + shlex.quote(item["id"] + ("/" + path if path else ""))

    projector = next(
        (
            f["name"]
            for f in model["files"]
            if "mmproj" in f["name"].lower() and f["name"].endswith(".gguf")
        ),
        None,
    )
    args = '--draft-model "$draft"'
    lines = [
        "Apple M3 or later, macOS 26.4 or newer and enough unified memory. Keep all GGUF shards and draft files together.",
        "weights=" + absolute(model, weights),
        "draft=" + absolute(draft),
    ]
    if projector:
        lines.append("projector=" + absolute(model, projector))
        args += ' --mmproj "$projector"'
    lines += [
        "cd splash-1.9.0-arm64-macos26",
        "./python/bin/python3 -s -m install.local " + args + ' -- "$weights"',
        './python/bin/python3 -s -m install.launcher serve --offline --model local/model --model-dir "$weights" '
        + args,
    ]
    return lines


def recipe(model, runtime, draft):
    lines = [
        "LocalFace · Apple silicon",
        "cd ~/LocalFace",
        "Run these steps manually from this folder. Inspect packages before opening them. Keep macOS security checks enabled.",
        "",
    ]
    comfy_notice = "Comfy Desktop is an installer. First launch requires internet to set up ComfyUI and dependencies. Test the complete workflow before going offline."
    if model["kind"] == "adapter":
        lines.append("This is an add-on. Supply a matching base model and workflow.")
    if model["kind"] == "runtime":
        if model["id"].startswith("Runtime-ComfyUI-"):
            lines.append(comfy_notice)
        archive = PACKAGES.get(model["id"])
        if archive and any(f["name"] == archive["name"] for f in model["files"]):
            filename = shlex.quote("./" + model["id"] + "/" + archive["name"])
            action = "open " if archive["name"].endswith(".dmg") else "tar -xf "
            lines.append(action + filename)
        return "\n".join(
            lines
            + [
                "Runtime only. Open a linked model in LocalFace and choose Get offline copy instructions for its setup instructions."
            ]
        )
    if not runtime:
        return "\n".join(
            lines + ["Files only. Open this model with a compatible local runtime."]
        )
    archive = PACKAGES.get(runtime["id"])
    if not archive or not any(f["name"] == archive["name"] for f in runtime["files"]):
        return "\n".join(
            lines
            + [
                "Custom runtime. Consult the supplied documentation for setup and compatibility."
            ]
        )
    runtime_file = shlex.quote("./" + runtime["id"] + "/" + archive["name"])
    model_dir = shlex.quote("./" + model["id"])
    if runtime["id"].startswith("Runtime-ComfyUI-"):
        return "\n".join(
            lines
            + [
                comfy_notice,
                "Open the disk image and drag Comfy Desktop into Applications.",
                "open " + runtime_file,
                "Use the workflow's instructions to install checkpoints, encoders, VAE and adapters in the correct folders. Diffusers repositories may require conversion.",
                "Model folder: " + model_dir,
            ]
        )
    if model["kind"] in ("image", "video", "adapter"):
        return "\n".join(
            lines
            + [
                "Choose a compatible generation workflow and verify its required components."
            ]
        )
    if runtime["id"].startswith("Runtime-oMLX-"):
        return "\n".join(
            lines
            + [
                "macOS 26–27. Open the disk image, copy oMLX to Applications and start it. Choose the parent folder of your MLX model as the model directory. Use local files only. A complete MLX snapshot must include its tokenizer and configuration.",
                "open " + runtime_file,
                "Model folder: " + model_dir,
            ]
        )
    lines += ["tar -xf " + runtime_file]
    if runtime["id"].startswith("Runtime-sherpa-onnx-"):
        return "\n".join(lines + speech_steps(model))
    weights = next(
        (
            f["name"]
            for f in model["files"]
            if f["name"].lower().endswith(".gguf") and "mmproj" not in f["name"].lower()
        ),
        None,
    )
    if not weights:
        return "\n".join(lines + ["No GGUF weights found. Check model compatibility."])
    target = shlex.quote("./" + model["id"] + "/" + weights)
    if runtime["id"].startswith("Runtime-llama.cpp-"):
        lines += [
            "./llama-b13548/llama-server -m "
            + target
            + " --host 127.0.0.1 --port 8080",
            "Open http://127.0.0.1:8080/ in your browser.",
        ]
    else:
        lines += splash_steps(model, draft, weights)
    return "\n".join(lines)


RESTORE_SCRIPT = r"""#!/bin/bash
# LocalFace only copies data. Read the instructions before running anything.
set -euo pipefail
umask 077
cd "$HOME"
mkdir -p LocalFace
cd LocalFace
fetch() {
  local dest="$1" url="$2" size="$3" sha="$4" part="$1.localface-part"
  mkdir -p "$(dirname "$dest")"
  printf '%s\n' "$dest"
  if [[ ! -e "$dest" ]]; then
    if [[ ! -f "$part" || $(wc -c < "$part") -ne $size ]]; then
      curl -q --fail --retry 2 -C - --progress-bar -o "$part" "$base/files/$url"
    fi
    local source="$part"
  else
    local source="$dest"
  fi
  echo 'Verifying SHA-256. Large models may take several minutes…'
  if [[ -z "$sha" ]]; then
    sha=$(curl -q -fsS --retry 2 "$base/sha256/$url")
  fi
  if [[ $(wc -c < "$source") -ne $size || $(openssl dgst -sha256 < "$source" | awk '{print $NF}') != "$sha" ]]; then
    echo "Verification failed. Move aside $source and retry." >&2
    exit 1
  fi
  if [[ "$source" == "$part" ]]; then mv -n "$part" "$dest"; fi
}
"""


def restore(host, model_id, runtime_id, include_draft, guide_only=False):
    if not re.fullmatch(r"[a-zA-Z0-9._-]+(:[0-9]{1,5})?", host):
        raise ValueError()
    items = {m["id"]: m for m in catalog("")}
    model = items[model_id]
    runtime = items[runtime_id] if runtime_id else None
    if runtime and (
        runtime_id not in model["runtimes"] or runtime["kind"] != "runtime"
    ):
        raise ValueError()
    draft = items[model["draft"]] if include_draft else None
    if draft and draft["kind"] != "draft":
        raise ValueError()
    guide = recipe(model, runtime, draft)
    if guide_only:
        return guide
    commands = [RESTORE_SCRIPT, "base=" + shlex.quote("http://" + host)]
    for item in (model, runtime, draft):
        if not item:
            continue
        package = PACKAGES.get(item["id"], {})
        for f in item["files"]:
            sha = package.get("sha", "") if package.get("name") == f["name"] else ""
            commands.append(
                shlex.join(
                    [
                        "fetch",
                        "./" + item["id"] + "/" + f["name"],
                        f["url"][7:],
                        str(f["size"]),
                        sha,
                    ]
                )
            )
    commands += [
        "guide=$(mktemp ./LocalFace-guide.XXXXXXXX)",
        "printf '%s\\n' " + shlex.quote(guide) + ' > "$guide"',
        'echo "Verified in $PWD. Next steps: $PWD/$guide"',
        'cat "$guide"',
    ]
    return "\n".join(commands) + "\n"


BROWSER = "/api/localface/"
TTL = 90 * 86400
RENEW_INTERVAL = 3600
SESSION_DIR = ".localface-sessions"
SESSION_LOCK = threading.Lock()


def key_matches(candidate):
    return isinstance(candidate, str) and hmac.compare_digest(
        candidate.encode(), KEY.encode()
    )


def session_record(token, host, action="check", duration=0):
    """Return validity, or remaining cookie seconds for a remembered renewal."""
    if not re.fullmatch("[a-f0-9]{64}", token):
        return False

    def sign(value):
        return hmac.digest(
            KEY.encode(), f"localface:{token}:{host}:{value}".encode(), "sha256"
        ).hex()

    marker = sign("id")
    directory = ROOT / SESSION_DIR
    with SESSION_LOCK:
        if action == "create":
            directory.mkdir(mode=0o700, exist_ok=True)
        try:
            fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return False
        try:
            now = int(time.time())

            def save(lifetime, rolling):
                value = ("r:" if rolling else "s:") + str(now + lifetime)
                name = marker if action == "create" else secrets.token_hex(32)
                out = os.open(
                    name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd
                )
                try:
                    with os.fdopen(out, "w") as f:
                        f.write(value + " " + sign(value))
                    if name != marker:
                        os.replace(name, marker, src_dir_fd=fd, dst_dir_fd=fd)
                except OSError:
                    os.unlink(name, dir_fd=fd)
                    raise

            if action == "create":
                save(duration, duration == TTL)
                return True
            if action == "delete":
                os.unlink(marker, dir_fd=fd)
                return True
            with os.fdopen(
                os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd),
                "rb",
            ) as f:
                record = f.read(96)
            match = re.fullmatch(rb"((?:[rs]:)?[0-9]{10}) ([0-9a-f]{64})", record)
            if not match:
                return False
            value, mac = match.groups()
            if not hmac.compare_digest(mac.decode(), sign(value.decode())):
                return False
            mode, _, expiry = value.rpartition(b":")
            remaining = int(expiry) - now
            if remaining <= 0:
                os.unlink(marker, dir_fd=fd)
                return False
            # Legacy records lack a mode. During their final day they could
            # be temporary, so leave those on their original deadline.
            if action == "renew" and (mode == b"r" or (not mode and remaining > 86400)):
                if remaining <= TTL - RENEW_INTERVAL:
                    save(TTL, True)
                    return TTL
                # Recover if a previous Set-Cookie response was lost.
                return remaining
            return True
        except FileNotFoundError:
            return False
        finally:
            os.close(fd)


def receive_upload(stream, length):
    """An 8-byte manifest length, UTF-8 JSON, then ordered raw files."""
    prefix = stream.read(8)
    if not re.fullmatch(rb"[0-9]{8}", prefix) or not 0 < int(prefix) <= min(
        1024 * 1024, length - 8
    ):
        raise ValueError("Invalid upload header")
    data = json.loads(stream.read(int(prefix)))
    name = data["id"]
    if not isinstance(name, str) or "/" in name:
        raise ValueError("Use one folder name")
    dest = safe(name)
    if dest.exists():
        raise FileExistsError()
    metadata = {**settings(data), **model_info(data)}
    if "title" in data:
        metadata["title"] = clean_text(data["title"], 240)
    files = data["files"]
    if not isinstance(files, list) or not 0 < len(files) <= 10000:
        raise ValueError("Choose between 1 and 10,000 files")
    total = remaining = length - 8 - int(prefix)
    seen = set()
    for entry in files:
        path = entry["name"]
        size = entry["size"]
        if not isinstance(path, str) or type(size) is not int or size < 0:
            raise ValueError("Invalid file path or size")
        if "sha256" in entry and (
            not isinstance(entry["sha256"], str)
            or not re.fullmatch("[a-fA-F0-9]{64}", entry["sha256"])
        ):
            raise ValueError("Invalid file SHA-256.")
        safe(name + "/" + path)
        if path.casefold() in seen:
            raise ValueError("Duplicate filename")
        seen.add(path.casefold())
        remaining -= size
    if remaining != 0:
        raise ValueError("File sizes do not match")
    if "civitai" in data:
        if len(files) != 1 or "civiSource" in data:
            raise ValueError("Choose one file for the selected Civitai version.")
        info, expected, origin = civi_selection(data, for_upload=True)
        if expected["size"] != total:
            raise ValueError("Size mismatch. Choose the exact Civitai file.")
        if files[0].get("sha256", expected["sha256"]).lower() != expected["sha256"]:
            raise ValueError("SHA-256 differs from the selected Civitai file.")
        files = [expected]
        metadata = {
            **info["metadata"],
            "kind": info["kind"],
            **metadata,
            "civitai": origin,
        }
    elif "civiSource" in data:
        metadata["civiSource"] = civi_reference(data["civiSource"])
    elif "originUrl" in data or "originRevision" in data:
        # Informational only. An upload is not a verified Hub checkout.
        metadata.update(origin_fields(data))
    metadata["originUrl"] = origins.source(
        dict(metadata, id=name, files=files), PACKAGES
    )
    space = TransferSpace(total)
    stage = ROOT / (".localface-import-" + secrets.token_hex(12))
    stage.mkdir(mode=0o700)
    try:
        records = {}
        for entry in files:
            digest = hashlib.sha256()
            parts = entry["name"].split("/")
            fd = os.open(stage, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in parts[:-1]:
                    try:
                        os.mkdir(part, dir_fd=fd)
                    except FileExistsError:
                        pass
                    child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
                with os.fdopen(
                    os.open(parts[-1], flags, 0o664, dir_fd=fd), "wb"
                ) as out:
                    remaining = entry["size"]
                    while remaining:
                        chunk = stream.read(min(remaining, 1024 * 1024))
                        if not chunk:
                            raise ValueError("Upload interrupted")
                        space.write(out, chunk)
                        digest.update(chunk)
                        remaining -= len(chunk)
                    if (
                        "sha256" in entry
                        and digest.hexdigest() != entry["sha256"].lower()
                    ):
                        raise ValueError(
                            "SHA-256 mismatch. Choose the exact Civitai file."
                            if "civitai" in data
                            else "SHA-256 mismatch. Check the uploaded file and retry."
                        )
                    record_hash(records, name, entry["name"], out, digest)
            finally:
                os.close(fd)
        if stage.is_symlink():
            raise ValueError("Invalid staging folder")
        space.refresh()
        save_meta(stage, metadata)
        stage.chmod(0o775)
        if dest.exists() or dest.is_symlink():
            raise FileExistsError()
        stage.rename(dest)
        cache_folder(dest)
        save_hashes(records)
        return {"ok": True, "id": name}
    finally:
        if stage.exists() and not stage.is_symlink():
            shutil.rmtree(stage)


def studio_workflow(site, version, file, sha):
    """Verify a bounded Civitai workflow download before returning any bytes."""
    from io import BytesIO
    from zipfile import is_zipfile

    limit = 5 * 1024**2
    model = version.get("model") or {}
    file = file or {}
    name = str(file.get("name", "")).lower()
    size = file.get("sizeKB")
    hashes = file.get("hashes")
    if not (
        (
            str(model.get("type", "")).lower() in ("workflow", "workflows")
            or str(file.get("type", "")).lower() == "workflow"
        )
        and name.endswith((".json", ".zip"))
        and file.get("virusScanResult") == "Success"
        and type(size) in (float, int)
        and 0 < size <= limit / 1024
        and isinstance(sha, str)
        and re.fullmatch("[a-f0-9]{64}", sha)
        and isinstance(hashes, dict)
        and str(hashes.get("SHA256", "")).lower() == sha
    ):
        raise ValueError("Choose a verified JSON or ZIP workflow up to 5 MiB.")
    number, file_id = public_id(version["id"]), public_id(file["id"])
    url = f"{site}/api/download/models/{number}?fileId={file_id}" + civi_variant(
        file, number
    )
    with upstream(url, account=True) as response:
        body = response.read(limit + 1)
    if len(body) > limit or hashlib.sha256(body).hexdigest() != sha:
        raise ValueError("Workflow size or checksum changed. Review the file again.")
    if name.endswith(".zip"):
        valid = is_zipfile(BytesIO(body))
    else:
        try:
            valid = isinstance(json.loads(body), dict)
        except (ValueError, RecursionError):
            valid = False
    if not valid:
        raise ValueError("The workflow does not match its file format.")
    return body


def lora_note(data):
    """Private library annotations survive creator refreshes and model reinstallation."""
    if not isinstance(data, dict):
        raise ValueError("Invalid note.")
    key = data.get("key")
    if not isinstance(key, str) or not re.fullmatch(
        r"version:[1-9][0-9]{0,14}|file:[^\x00-\x1f]{1,2400}", key
    ):
        raise ValueError("Choose a model or LoRA first.")
    root = ROOT / ".localface-notes"
    path = root / (hashlib.sha256(key.encode()).hexdigest() + ".json")
    with EDIT_LOCK:
        if root.is_symlink() or path.is_symlink():
            raise ValueError("Check the notes folder.")
        current = {"text": "", "revision": ""}
        if path.exists():
            if not path.is_file() or path.stat().st_size > 100000:
                raise ValueError("Check the saved note.")
            raw = json.loads(path.read_text())
            if (
                not isinstance(raw, dict)
                or not isinstance(raw.get("text"), str)
                or not isinstance(raw.get("revision"), str)
            ):
                raise ValueError("Invalid note on disk.")
            current = {"text": raw["text"], "revision": raw["revision"]}
        if "text" not in data:
            return current
        if data.get("revision") != current["revision"]:
            return dict(current, conflict=True)
        text = data["text"]
        if not isinstance(text, str) or len(text) > 12000 or "\x00" in text:
            raise ValueError("Use up to 12,000 characters.")
        updated = dict(text=text, revision=secrets.token_hex(16))
        root.mkdir(exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp) / "note"
            with stage.open("x", encoding="utf-8") as f:
                json.dump(updated, f, ensure_ascii=False)
            stage.chmod(0o600)
            stage.replace(path)
        return updated


def dashboard_snapshot():
    """Summarize only the existing library catalog, without fetching online data."""
    disk = shutil.disk_usage(ROOT)
    rows = []
    total = saved = 0
    for m in catalog(""):
        guide = m.get("civitai") or {}
        saved += guide.get("savedExamples", 0)
        total += guide.get("exampleCount", 0)
        rows.append(
            dict(
                name=m.get("title") or guide.get("name") or m["id"],
                id=m["id"],
                size=m["size"],
                kind=m["kind"],
                files=len(m["files"]),
                time=max((f["modified"] for f in m["files"]), default=0),
            )
        )
    return dict(
        scope="nas",
        disk=dict(total=disk.total, free=disk.free),
        rows=rows,
        saved=saved,
        examples=total,
        transfer=TASK.get("state", "idle"),
        checking=UPDATES["running"],
    )


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(120)

    def log_message(self, *args):
        pass

    def send(self, data, status=200, kind="application/json", headers=None):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if getattr(self, "renewed_cookie", None):
            self.send_header("Set-Cookie", self.renewed_cookie)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def studio_civitai(self, data):
        """Use site-specific accounts without exposing their keys to clients."""
        if data == {}:
            try:
                free = shutil.disk_usage(ROOT).free
            except OSError:
                # A share error should not prevent authenticated metadata lookups.
                free = None
            return self.send(
                {site: bool(civi_key(site)) for site in CIVI_SITES}
                | {
                    "workflowFiles": True,
                    "generationData": True,
                    "uploadHashes": True,
                    "originLinks": True,
                    "freeBytes": free,
                    "reserveBytes": RESERVE,
                }
            )
        site = data.get("site")
        number = public_id(data["id"])
        if site not in CIVI_SITES or (
            not civi_key(site)
            and not (
                data.get("kind") in ("guide", "gallery", "guide-example")
                and saved_guide(guide_path(site, number), number)
            )
        ):
            raise ValueError("Configure the selected site's API key in LocalFace.")
        if data.get("kind") == "guide":
            guide = studio_guide(site, number, refresh=data.get("refresh") is True)
            if guide.get("layout") == 2 and not guide.get("cacheError"):
                queue_guide(site, number)
            return self.send(guide)
        if data.get("kind") == "gallery":
            guide = studio_guide(site, number, refresh=data.get("refresh") is True)
            rows = []
            for row in guide["images"]:
                digest = hashlib.sha256(row["url"].encode()).hexdigest()
                rows.append(dict(type=row["type"], token=digest))
            if not guide.get("cacheError"):
                queue_guide(site, number)
            return self.send(
                dict(guide, images=rows, savedExamples=saved_examples(guide))
            )
        if data.get("kind") == "guide-example":
            body, mime = studio_guide_example(site, number, data.get("example"))
            return self.send(body, kind=mime)
        if data.get("kind") == "generation":
            # Use only the requested site's key and a locally constructed ID query.
            encoded = quote(
                json.dumps({"json": {"id": number}}, separators=(",", ":")), safe=""
            )
            url = f"{site}/api/trpc/image.getGenerationData?input={encoded}"
            try:
                with upstream(url, account=True) as response:
                    body = response.read(2_000_001)
                if len(body) > 2_000_000:
                    return self.send({"status": "tooLarge"})
                details = json.loads(body)["result"]["data"]["json"]
                if not isinstance(details, dict) or details.get("type") not in (
                    "image",
                    "video",
                ):
                    return self.send({"status": "unavailable"})
                resources = []
                for item in (details.get("resources") or [])[:100]:
                    if (
                        not isinstance(item, dict)
                        or item.get("imageId", number) != number
                    ):
                        continue
                    resources.append(
                        {
                            key: item[key]
                            for key in (
                                "modelVersionId",
                                "versionId",
                                "modelId",
                                "modelName",
                                "versionName",
                                "modelType",
                                "baseModel",
                                "strength",
                            )
                            if key in item and type(item[key]) in (int, float, str)
                        }
                    )
                meta = details.get("meta")
                result = dict(
                    status="ok",
                    id=number,
                    type=details["type"],
                    resources=resources,
                    meta=meta if isinstance(meta, dict) else {},
                )
                if len(json.dumps(result, allow_nan=False)) > 2_000_000:
                    return self.send({"status": "tooLarge"})
            except ValueError as exc:
                return self.send(
                    {"status": "denied" if str(exc) == CIVI_ACCESS else "unavailable"}
                )
            except (
                OSError,
                http.client.HTTPException,
                KeyError,
                TypeError,
                RecursionError,
            ):
                return self.send({"status": "unavailable"})
            return self.send(result)
        if data.get("kind") == "image":
            url = f"{site}/api/v1/images?imageId={number}&withMeta=true&nsfw=X"
            with upstream(url, account=True) as response:
                body = response.read(2_000_001)
            if len(body) > 2_000_000:
                raise ValueError("Civitai metadata exceeds the Studio limit.")
            rows = json.loads(body).get("items", [])
            return self.send(
                {
                    "items": [
                        r
                        for r in rows
                        if isinstance(r, dict)
                        and r.get("id") == number
                        and r.get("type", "image") in ("image", "video")
                    ]
                }
            )
        if data.get("kind") not in ("version", "file", "workflow"):
            raise ValueError("Choose image, version, file or workflow.")
        version = civi_api("model-versions/" + str(number), site)
        if version.get("id") != number:
            raise ValueError("Version changed.")
        if data["kind"] == "version":
            # Studio constructs download requests by ID. Leave upstream URLs
            # and unrelated creator/account fields out of the response.
            keys = (
                "id",
                "name",
                "type",
                "sizeKB",
                "hashes",
                "metadata",
                "virusScanResult",
                "pickleScanResult",
            )
            model = version.get("model") or {}
            return self.send(
                dict(
                    id=number,
                    name=version.get("name"),
                    modelId=version.get("modelId"),
                    baseModel=version.get("baseModel"),
                    model={k: model.get(k) for k in ("name", "type")},
                    files=[
                        {k: f[k] for k in keys if k in f}
                        for f in version.get("files", [])
                        if isinstance(f, dict)
                    ],
                )
            )
        file_id = public_id(data["fileId"])
        file = next(
            (
                f
                for f in version.get("files", [])
                if isinstance(f, dict) and f.get("id") == file_id
            ),
            None,
        )
        if data["kind"] == "workflow":
            return self.send(
                studio_workflow(site, version, file, data.get("sha")),
                kind="application/octet-stream",
            )
        if not file or file.get("type") not in ("Model", "Diffusion Model"):
            raise ValueError(
                "Selected model file unavailable. Review the version again."
            )
        # Match Studio's tensor formats. Studio verifies the downloaded digest
        # and parses weights with its format-specific validators before use.
        name = str(file.get("name") or "").lower()
        kind = str((version.get("model") or {}).get("type") or "").lower()
        if not name.endswith(
            (".safetensors", ".sft", ".gguf", ".ckpt", ".pt", ".pth", ".bin")
        ):
            raise ValueError("Unsupported model file format.")
        if name.endswith(".gguf") and kind in ("lora", "locon", "lycoris", "dora"):
            raise ValueError("GGUF LoRAs are not supported.")
        if any(
            file.get(k) != "Success" for k in ("virusScanResult", "pickleScanResult")
        ):
            raise ValueError("Civitai has not confirmed both file scans.")
        if not (
            re.fullmatch("[a-f0-9]{64}", data.get("sha", ""))
            and str((file.get("hashes") or {}).get("SHA256", "")).lower() == data["sha"]
        ):
            raise ValueError("File checksum changed. Review the version again.")
        size = round(float(file["sizeKB"]) * 1024)
        if not 0 < size <= 24 * 1024**3:
            raise ValueError("Unsupported file size.")
        with upstream(
            f"{site}/api/download/models/{number}?fileId={file_id}"
            + civi_variant(file, number),
            account=True,
        ) as response:
            if int(response.getheader("Content-Length", str(size))) != size:
                raise ValueError("File size changed.")
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while size:
                    chunk = response.read(min(1024**2, size))
                    if not chunk:
                        self.close_connection = True
                        break
                    self.wfile.write(chunk)
                    size -= len(chunk)
            except (OSError, http.client.HTTPException):
                self.close_connection = True

    def token(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        return cookies["lf_device"].value if "lf_device" in cookies else ""

    def device_cookie(self, token, max_age):
        secure = "; Secure" if self.headers["Origin"].startswith("https://") else ""
        return f"lf_device={token}; Path={BROWSER}; HttpOnly; SameSite=Strict{secure}{max_age}"

    def signed_in(self, renew=False):
        token = self.token()
        try:
            valid = session_record(
                token, self.headers.get("Host", ""), "renew" if renew else "check"
            )
            if type(valid) is int:
                self.renewed_cookie = self.device_cookie(token, f"; Max-Age={valid}")
            return bool(valid)
        except OSError:
            return False

    def sign(self, login):
        host = self.headers["Host"]
        token = ""
        max_age = "; Max-Age=0"
        try:
            if login:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError()
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict) or not key_matches(data.get("key")):
                    return self.send({"error": "Check your admin key."}, 403)
                remember = data.get("remember", True) is True
                max_age = f"; Max-Age={TTL}" if remember else ""
                token = secrets.token_hex(32)
                session_record(token, host, "create", TTL if remember else 86400)
            session_record(self.token(), host, "delete")
        except ValueError:
            return self.send({"error": "Invalid sign-in request."}, 400)
        except OSError:
            return self.send(
                {
                    "error": "Cannot save device settings. Check model share permissions."
                },
                503,
            )
        cookie = self.device_cookie(token, max_age)
        return self.send({"signedIn": login}, headers={"Set-Cookie": cookie})

    def do_GET(self):
        if self.path == BROWSER + "session":
            return self.send({"signedIn": self.signed_in()})
        u = urlsplit(self.path)
        if u.path.startswith("/hf/"):
            return self.hub_request(u)
        if u.path == "/":
            return self.send(
                Path(__file__).with_name("index.html").read_bytes(),
                kind="text/html; charset=utf-8",
            )
        if u.path in ("/icon.png", "/favicon.ico"):
            return self.send(
                Path(__file__).with_name("icon.png").read_bytes(), kind="image/png"
            )
        if u.path == "/api/updates":
            return self.send(update_status())
        if u.path == "/api/packages":
            return self.send(PACKAGES)
        if u.path.startswith("/hash-progress/"):
            try:
                path = safe(unquote(u.path[len("/hash-progress/") :]))
                st = path.stat()
                if not path.is_file():
                    raise ValueError()
                oid = blob_id(path.relative_to(ROOT).as_posix(), st)
                return self.send(dict(done=HASH_PROGRESS.get(oid, 0), total=st.st_size))
            except (OSError, ValueError):
                return self.send({}, 404)
        if u.path.startswith("/sha256/"):
            try:
                path = safe(unquote(u.path[8:]))
                st = path.stat()
                if not path.is_file():
                    raise ValueError()
                value = checksum(path, blob_id(path.relative_to(ROOT).as_posix(), st))
                return self.send(value.encode(), kind="text/plain")
            except (OSError, ValueError):
                return self.send({}, 404)
        if u.path in ("/restore.sh", "/api/guide"):
            try:
                params = parse_qs(u.query)
                script = restore(
                    self.headers.get("Host", ""),
                    params["id"][0],
                    params.get("runtime", [""])[0],
                    params.get("draft", ["0"])[0] == "1",
                    u.path == "/api/guide",
                )
                return self.send(
                    script.encode(),
                    kind="text/plain; charset=utf-8"
                    if u.path == "/api/guide"
                    else "application/octet-stream",
                )
            except (ValueError, KeyError):
                return self.send(
                    {"error": "Check the selected folders and runtime links."}, 400
                )
        if u.path == "/api/dashboard":
            return self.send(dashboard_snapshot())
        if u.path in ("/dashboard", "/dashboard.js", "/dashboard.css"):
            name, mime = {
                "/dashboard": ("dashboard.html", "text/html; charset=utf-8"),
                "/dashboard.js": ("dashboard.js", "text/javascript"),
                "/dashboard.css": ("dashboard.css", "text/css"),
            }[u.path]
            return self.send(Path(__file__).with_name(name).read_bytes(), kind=mime)
        if u.path == "/api/models":
            params = parse_qs(u.query)
            return self.send(catalog(params.get("q", [""])[0], params))
        if u.path == "/api/status":
            if UPDATES["running"] and TASK["state"] != "downloading":
                return self.send({"state": "checking"})
            return self.send(TASK)
        if not u.path.startswith("/files/"):
            return self.send({}, 404)
        return self.send_file(unquote(u.path[7:]))

    def hub_error(self, code, sha=None):
        msg = {
            "EntryNotFound": "File is not stored locally.",
            "RepoNotFound": "No unique local model for this ID.",
            "RevisionNotFound": "Only main and the current local snapshot are available.",
        }[code]
        headers = {"X-Error-Code": code, "X-Error-Message": msg}
        if sha:
            headers["X-Repo-Commit"] = sha
        return self.send({"error": msg}, 404, headers=headers)

    def hub_request(self, u):
        path = unquote(u.path[4:])
        params = parse_qs(u.query)
        items = [m for m in catalog("") if "hub" in m]
        if self.command != "POST" and path in ("api/models", "api/models/"):
            search = params.get("search", [""])[0].casefold()
            author = params.get("author", [""])[0]
            filters = {
                v.strip().casefold() for v in params.get("filter", []) if v.strip()
            }
            pipeline = params.get("pipeline_tag", [""])[0].casefold()
            results = []
            for item in items:
                repo = item["hub"]["id"]
                if search not in repo.casefold() or (
                    author and repo.split("/")[0] != author
                ):
                    continue
                model = hub_model(item, repo)
                if pipeline and model.get("pipeline_tag", "").casefold() != pipeline:
                    continue
                if filters.issubset({t.casefold() for t in model["tags"]}):
                    results.append(model)
            limit = params.get("limit", [""])[0]
            if re.fullmatch("[0-9]{1,9}", limit):
                results = results[: int(limit)]
            return self.send(results)
        api = path.startswith("api/models/")
        parts = path.removeprefix("api/models/").split("/", 4)
        repo = "/".join(parts[:2])
        item = next(
            (m for m in items if repo in (m["hub"]["id"], m["hub"]["localId"])), None
        )
        if not item:
            return self.hub_error("RepoNotFound")
        sha = item["hub"]["sha"]
        action = parts[2] if len(parts) > 2 else ""
        revision = parts[3] if len(parts) > 3 else "main"
        filename = parts[4] if len(parts) > 4 else ""
        if revision not in ("main", sha):
            return self.hub_error("RevisionNotFound")
        if self.command == "POST":
            if not api or action != "paths-info" or len(parts) != 4:
                return self.send({}, 405)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length < 1024 * 1024:
                    raise ValueError()
                form = parse_qs(self.rfile.read(length).decode(), max_num_fields=10000)
            except ValueError:
                return self.send({}, 400)
            tree = hub_tree(item)
            return self.send([tree[k] for k in form.get("paths", []) if k in tree])
        if api:
            if (not action and len(parts) <= 3) or (
                action == "revision" and len(parts) == 4
            ):
                return self.send(hub_model(item, repo))
            if action == "refs" and len(parts) == 3:
                return self.send(
                    dict(
                        branches=[
                            dict(name="main", ref="refs/heads/main", targetCommit=sha)
                        ],
                        tags=[],
                        converts=[],
                    )
                )
            if action == "tree" and len(parts) >= 4:
                tree = hub_tree(item)
                directory = filename.rstrip("/")
                if directory and tree.get(directory, {}).get("type") != "directory":
                    return self.hub_error("EntryNotFound", sha)
                prefix = directory + "/" if directory else ""
                recursive = params.get("recursive", ["false"])[0].lower() in (
                    "true",
                    "1",
                )
                return self.send(
                    [
                        tree[k]
                        for k in sorted(tree)
                        if k.startswith(prefix)
                        and (recursive or "/" not in k[len(prefix) :])
                    ]
                )
        elif action in ("resolve", "raw") and filename:
            entry = next((f for f in item["files"] if f["name"] == filename), None)
            if entry:
                return self.send_file(item["id"] + "/" + filename, sha, entry["oid"])
        return self.hub_error("EntryNotFound", sha)

    def send_file(self, relative, sha=None, oid=None):
        with reading(relative.split("/", 1)[0]):
            return self.stream_file(relative, sha, oid)

    def stream_file(self, relative, sha, oid):
        try:
            path = safe(relative)
            if not path.is_file():
                raise ValueError()
            file = path.open("rb")
        except (ValueError, OSError):
            if sha:
                return self.hub_error("EntryNotFound", sha)
            return self.send({}, 404)
        with file:
            st = os.fstat(file.fileno())
            if oid and blob_id(relative, st) != oid:
                return self.hub_error("RevisionNotFound")
            size = st.st_size
            start, end = 0, size - 1
            r = self.headers.get("Range")
            etag = '"' + oid + '"' if oid else None
            if etag and self.headers.get("If-Range", etag) != etag:
                r = None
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
            if sha:
                self.send_header("X-Repo-Commit", sha)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, no-cache")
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
        if self.path.startswith("/hf/"):
            return self.hub_request(urlsplit(self.path))
        global TASK
        if self.path == "/api/runtime-report":
            try:
                if (
                    self.headers.get("Transfer-Encoding")
                    or len(self.headers.get_all("Content-Length", [])) != 1
                    or len(self.headers.get_all("X-LocalFace-Runtime", [])) != 1
                ):
                    raise PermissionError()
                length = int(self.headers["Content-Length"])
                if not 0 < length <= 16384:
                    raise ValueError("Limit reports to 16 KiB.")
                return self.send(
                    accept_report(
                        self.headers["X-LocalFace-Runtime"],
                        json.loads(self.rfile.read(length)),
                    )
                )
            except PermissionError:
                return self.send({"error": "Pair Studio under Runtime updates."}, 403)
            except (TypeError, ValueError, RecursionError) as exc:
                return self.send(
                    {
                        "error": str(exc)
                        if isinstance(exc, ValueError)
                        else "Invalid runtime report."
                    },
                    400,
                )
        if self.path.startswith(BROWSER):
            host = self.headers.get("Host", "")
            if (
                not host
                or self.headers.get("Origin")
                not in ("http://" + host, "https://" + host)
                or self.headers.get("X-LocalFace") != "1"
            ):
                return self.send(
                    {"error": "Open LocalFace directly from its usual address."}, 403
                )
            action = self.path[len(BROWSER) :]
            if action in ("login", "logout"):
                return self.sign(action == "login")
            active = self.signed_in(renew=True)
            if action == "session":
                return self.send({"signedIn": active})
            if not active:
                return self.send({"error": "Sign in to continue."}, 401)
            self.path = "/api/" + action
        elif not key_matches(self.headers.get("X-Admin-Key", "")):
            return self.send({"error": "Check your admin key"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.path == "/api/upload":
                if (
                    self.headers.get("Transfer-Encoding")
                    or len(self.headers.get_all("Content-Length", [])) != 1
                    or length < 8
                ):
                    return self.send({"error": "Expected a fixed-length upload."}, 400)
                if not LOCK.acquire(False):
                    return self.send({"error": "Another transfer is running."}, 409)
                TASK = {"state": "uploading"}
                try:
                    result = receive_upload(self.rfile, length)
                    TASK = {"state": "complete", "file": result["id"]}
                except FileExistsError:
                    return self.send(
                        {
                            "error": "Folder or filename already exists. Choose another name."
                        },
                        409,
                    )
                except StorageError as e:
                    TASK = {"state": "error", "message": str(e)}
                    return self.send({"error": str(e)}, 507)
                except OSError as e:
                    if disk_full(e):
                        TASK = {"state": "error", "message": DISK_FULL}
                        return self.send({"error": DISK_FULL}, 507)
                    return self.send(
                        {
                            "error": "Upload failed. Check free space and share permissions."
                        },
                        500,
                    )
                finally:
                    if TASK["state"] == "uploading":
                        TASK = {"state": "idle"}
                    LOCK.release()
                return self.send(result, 201)
            if not 0 < length < 1024 * 1024:
                raise ValueError("Invalid request length")
            data = json.loads(self.rfile.read(length))
            if self.path in (
                "/api/runtime-pair",
                "/api/runtime-revoke",
                "/api/runtime-devices",
            ):
                return self.send(device_action(self.path[5:], data))
            if self.path == "/api/delete":
                try:
                    result = delete_model(data)
                except DeleteConflict as exc:
                    return self.send({"error": str(exc)}, 409)
                return self.send(result)
            if self.path == "/api/updates":
                if (
                    isinstance(data, dict)
                    and set(data) == {"keep"}
                    and type(data["keep"]) is int
                    and data["keep"] in (1, 2)
                ):
                    with POLICY_LOCK:
                        state = load_policy()
                        state["keep"] = data["keep"]
                        store_policy(state)
                    return self.send(update_status())
                if (
                    isinstance(data, dict)
                    and list(data) == ["enabled"]
                    and type(data["enabled"]) is bool
                ):
                    save_updates(enabled=data["enabled"])
                    return self.send(update_status())
                if (
                    isinstance(data, dict)
                    and list(data) == ["check"]
                    and data["check"] is True
                ):
                    if not start_updates():
                        return self.send(
                            {
                                "error": "A transfer is in progress. Try again when it finishes."
                            },
                            409,
                        )
                    return self.send(update_status(), 202)
                raise ValueError("Choose Check now or a daily update setting.")
            if self.path == "/api/space":
                try:
                    return self.send(check_space(data["bytes"]))
                except StorageError as e:
                    return self.send({"error": str(e)}, 507)
            if self.path == "/api/lora-note":
                return self.send(lora_note(data), headers={"Cache-Control": "no-store"})
            if self.path == "/api/origin":
                if not isinstance(data, dict):
                    raise ValueError("Invalid source details.")
                return self.send(backfill_origin(data))
            if self.path == "/api/studio-civitai":
                if length > 4096 or not isinstance(data, dict):
                    raise ValueError("Invalid Studio request.")
                return self.studio_civitai(data)
            if self.path == "/api/civitai":
                if data != {}:
                    raise ValueError("Configure Civitai access in the Unraid console.")
                return self.send(
                    {
                        site.rsplit(".", 1)[1]: bool(civi_key(site))
                        for site in CIVI_SITES
                    }
                )
            if self.path in ("/api/preview", "/api/import") and (
                "hubRoute" in data
                or data.get("vpn", "off") != "off"
                or data.get("hfAccount")
            ):
                raise ValueError(
                    "Use the Studio model route for VPN or account access."
                )
            if self.path in ("/api/hub-preview", "/api/hub-import"):
                route = hub_route(data)
                if self.path == "/api/hub-preview":
                    if data.get("card"):
                        return self.send(route.index(data["card"]))
                    return self.send(lookup(data["repo"], route))
                if (
                    not data.get("repo")
                    or "civitai" in data
                    or (
                        data.get("confirm") is not True
                        and data.get("terms") is not True
                    )
                ):
                    raise ValueError(
                        "Confirm the selected repository and files before importing."
                    )
                data["hubRoute"] = True
                self.path = "/api/import"
            if self.path == "/api/preview":
                if "civitai" in data:
                    return self.send(civi_lookup(data["civitai"], for_upload=True))
                return self.send(lookup(data["repo"]))
            name = data["id"]
            if "/" in name:
                raise ValueError("Use a single folder name")
            folder = safe(name)
            opts = settings(data)
            changes = model_info(data)
            if self.path == "/api/edit" and folder.is_dir():
                with EDIT_LOCK:
                    meta = read_card(folder)
                    for key in ("title", "description"):
                        if key in data:
                            if not isinstance(data[key], str):
                                raise ValueError("Use a text value")
                            meta[key] = data[key]
                    if "originUrl" in data:
                        if (
                            meta.get("repo")
                            or meta.get("civitai")
                            or meta.get("civiSource")
                        ):
                            raise ValueError(
                                "This source is linked to the imported version."
                            )
                        meta.update(origin_fields(data))
                    meta.update(opts)
                    meta.update(changes)
                    save_meta(folder, meta)
                return self.send({"ok": True})
            if self.path != "/api/import":
                return self.send({}, 404)
            if folder.exists():
                return self.send(
                    {"error": "That folder already exists. Choose another name."}, 409
                )
            if "civitai" in data:
                civi_source(data["civitai"])
                public_id(data["fileId"])
                if any(
                    k in data for k in ("url", "repo", "filename", "files", "sha256")
                ) or not re.fullmatch("[a-f0-9]{64}", data.get("revision", "")):
                    raise ValueError(
                        "Preview the Civitai link and choose a file first."
                    )
            elif data.get("repo"):
                if (
                    not data.get("files")
                    or not isinstance(data["files"], list)
                    or not data.get("revision")
                ):
                    raise ValueError("Preview the repository and select files first")
            else:
                safe(data["filename"])
                host = (urlsplit(data["url"]).hostname or "").rstrip(".")
                if re.search(r"(^|\.)civitai\.(com|red)$", host):
                    raise ValueError(
                        "Use Paste link for Civitai. Remove all credentials."
                    )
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
        except CivitaiHTTPError as e:
            return self.send(
                dict(error=str(e), upstreamStatus=e.status, upstreamSource=e.source),
                502,
            )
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
    UPDATES.update(read_updates())
    GUIDE_ACTIVE = True
    threading.Thread(target=cache_library, daemon=True).start()
    threading.Thread(target=schedule, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8090), Handler).serve_forever()
