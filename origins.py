"""Public source pages only. Never persist credentials, signed downloads or arbitrary query strings."""

import re
from urllib.parse import urlsplit, parse_qs

import releases


def clean(value):
    if not isinstance(value, str) or len(value) > 2048 or not value.isprintable():
        return ""
    try:
        u = urlsplit(value.strip())
    except ValueError:
        return ""
    host = u.netloc.lower()
    if u.scheme != "https" or not re.fullmatch(r"[a-z0-9.-]+", host):
        return ""
    path = u.path.strip("/")
    if host in ("civitai.com", "civitai.red", "www.civitai.com", "www.civitai.red"):
        base = "https://" + host.removeprefix("www.")
        match = re.fullmatch(r"models/([1-9][0-9]*)(?:/[^/]*)?", path)
        if match:
            ver = parse_qs(u.query).get("modelVersionId", [""])[0]
            return (
                base
                + "/models/"
                + match[1]
                + ("?modelVersionId=" + ver if re.fullmatch("[1-9][0-9]*", ver) else "")
            )
        match = re.fullmatch(
            r"(?:model-versions|api/download/models)/([1-9][0-9]*)", path
        )
        return base + "/model-versions/" + match[1] if match else ""
    if host in ("huggingface.co", "hf.co", "www.huggingface.co", "github.com"):
        parts = path.split("/")
        if len(parts) < 2 or not all(
            re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}", v) and ".." not in v
            for v in parts[:2]
        ):
            return ""
        if host != "github.com":
            return "https://huggingface.co/" + "/".join(parts[:2])
        root = "https://github.com/" + "/".join(parts[:2])
        if (
            len(parts) >= 5
            and parts[2] == "releases"
            and parts[3] in ("tag", "download")
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*", parts[4])
        ):
            return root + "/releases/tag/" + parts[4]
        return root
    if host in ("www.abliteratedmodels.org", "abliteratedmodels.org") and re.fullmatch(
        r"[A-Za-z0-9/_-]+", path
    ):
        return "https://www.abliteratedmodels.org/" + path
    return ""


def source(item, packages):
    url = clean(item.get("originUrl"))
    if url:
        return url
    c = item.get("civitai") or item.get("studioCivi")
    if isinstance(c, dict):
        site = c.get("site", "https://civitai.com")
        if site in ("https://civitai.com", "https://civitai.red"):
            model = str(c.get("modelId", ""))
            ver = str(c.get("versionId", ""))
            if re.fullmatch("[1-9][0-9]*", model):
                return clean(f"{site}/models/{model}?modelVersionId={ver}")
            if re.fullmatch("[1-9][0-9]*", ver):
                return site + "/model-versions/" + ver
        url = clean(c.get("originUrl")) or clean(c.get("url"))
        if url:
            return url
    if url := clean(item.get("civiSource")):
        return url
    repo = item.get("repo")
    if isinstance(repo, str) and repo.count("/") == 1:
        if url := clean("https://huggingface.co/" + repo):
            return url
    key = item.get("id") or item.get("item") or ""
    if not isinstance(key, str):
        return ""
    if url := clean(packages.get(key, {}).get("url")):
        return url
    if key.startswith(("Runtime-Studio-Core-", "Runtime-ComfyUI-", "ComfyUI Core")):
        return "https://github.com/Comfy-Org/ComfyUI"
    if key.startswith("Runtime-LocalFace-Studio-Mac-"):
        return "https://github.com/Untitled1-Agent/LocalFace-Studio"
    if key.startswith("Runtime-Hermes-Mac-"):
        return "https://github.com/NousResearch/hermes-agent"
    try:
        family, version = releases.identify(key)
        tag = ("v" if family in ("sherpa-onnx", "oMLX") else "") + version
        return "https://github.com/" + releases.REPOS[family] + "/releases/tag/" + tag
    except ValueError:
        return ""


def conversion(folder):
    """Read an explicit publisher receipt from a local conversion."""
    import json

    for path in folder.glob("*-conversion.json"):
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
                continue
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict):
                continue
            repo = data.get("source")
            revision = data.get("revision")
            if (
                isinstance(repo, str)
                and repo.count("/") == 1
                and isinstance(revision, str)
                and re.fullmatch("[a-f0-9]{40}", revision)
            ):
                link = source({"repo": repo}, {})
                if link:
                    return dict(originUrl=link, originRevision=revision)
        except (OSError, ValueError, RecursionError):
            continue
    return {}
