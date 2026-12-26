"""Pure GitHub release policy shared by LocalFace and independent clients."""

import re

REPOS = {
    "Splash": "incoai/splash",
    "oMLX": "jundot/omlx",
    "sherpa-onnx": "k2-fsa/sherpa-onnx",
    "llama.cpp": "ggml-org/llama.cpp",
}
_NAMES = {
    "Splash": "splash-{}-arm64-macos26.tar.gz",
    "oMLX": "oMLX-{}-macos26-27.dmg",
    "sherpa-onnx": "sherpa-onnx-v{}-osx-arm64-shared.tar.bz2",
    "llama.cpp": "llama-{}-bin-macos-arm64.tar.gz",
}
_NUMBER = r"(?:0|[1-9][0-9]{0,7})"


def identify(runtime_id):
    for family in REPOS:
        prefix = "Runtime-" + family + "-"
        if isinstance(runtime_id, str) and runtime_id.startswith(prefix):
            version = runtime_id[len(prefix) :]
            pattern = (
                "b" + _NUMBER
                if family == "llama.cpp"
                else rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}"
            )
            if re.fullmatch(pattern, version):
                return family, version
    raise ValueError("No supported stable Apple silicon build for this version.")


def newer(runtime_id, baseline_id):
    family, version = identify(runtime_id)
    other, baseline = identify(baseline_id)

    def numbers(v):
        return tuple(map(int, v.removeprefix("b").split(".")))

    return family == other and numbers(version) > numbers(baseline)


def _tag(family, version):
    identify(f"Runtime-{family}-{version}")
    return ("v" if family in ("sherpa-onnx", "oMLX") else "") + version


def api_url(family, version=None):
    if family not in REPOS:
        raise ValueError("Unsupported runtime.")
    root = "https://api.github.com/repos/" + REPOS[family] + "/releases"
    if version is not None:
        return root + "/tags/" + _tag(family, version)
    # Sherpa's latest tag often points to nightly or a model bundle.
    return root + ("?per_page=6" if family == "sherpa-onnx" else "/latest")


def package(family, data, version=None):
    """Return canonical (runtime_id, spec) from a trusted api_url response."""
    api_url(family, version)
    if family == "sherpa-onnx" and version is None:
        if not isinstance(data, list):
            raise ValueError("Expected the official release feed.")
        candidates = [
            d
            for d in data
            if isinstance(d, dict)
            and re.fullmatch(
                r"v[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}", str(d.get("tag_name"))
            )
            and d.get("prerelease") is False
            and d.get("draft") is False
        ]
        if not candidates:
            raise ValueError("No stable version in recent releases.")
        data = max(
            candidates, key=lambda d: tuple(map(int, d["tag_name"][1:].split(".")))
        )
    if (
        not isinstance(data, dict)
        or data.get("draft") is not False
        or data.get("prerelease") is not False
    ):
        raise ValueError("Only published stable releases are eligible.")
    tag = data.get("tag_name")
    if not isinstance(tag, str):
        raise ValueError("Missing version tag.")
    value = tag.removeprefix("v") if family in ("sherpa-onnx", "oMLX") else tag
    if _tag(family, value) != tag or version is not None and version != value:
        raise ValueError("Official release tag mismatch.")
    name = _NAMES[family].format(value)
    url = f"https://github.com/{REPOS[family]}/releases/download/{tag}/{name}"
    candidates = [
        a
        for a in data.get("assets") or []
        if isinstance(a, dict) and a.get("name") == name
    ]
    if len(candidates) != 1:
        raise ValueError("No unique supported Apple silicon package.")
    asset = candidates[0]
    size = asset.get("size")
    sha = asset.get("digest")
    if asset.get("state") != "uploaded" or asset.get("browser_download_url") != url:
        raise ValueError("No matching official download URL.")
    if type(size) is not int or not 0 < size <= 2**30:
        raise ValueError("Missing size or package exceeds 1 GiB.")
    if not isinstance(sha, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", sha):
        raise ValueError("No official SHA-256 digest.")
    return f"Runtime-{family}-{value}", dict(name=name, url=url, size=size, sha=sha[7:])
