import concurrent.futures
import json
import os
from pathlib import Path
import re
import tempfile
import time
import urllib.error
import urllib.request

from .common import NETWORK_WORKERS, SHA, read_lock, run


def request(url):
    headers = {"User-Agent": "openwrt_build", "Accept": "application/vnd.github+json"}
    token = os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = "Bearer " + token
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=45) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            retryable = error.code in (408, 429, 500, 502, 503, 504) or (
                error.code == 403 and (error.headers or {}).get("X-RateLimit-Remaining") == "0")
            if not retryable or attempt == 2:
                raise
            error.close()
        except OSError:
            if attempt == 2:
                raise
        time.sleep(attempt + 1)


def resolve(repo, branch=None, commit=None):
    if commit:
        if not SHA.fullmatch(commit):
            raise ValueError("A pinned commit must be a full 40-character SHA")
        return commit
    ref = "refs/heads/" + branch if branch else "HEAD"
    lines = run("git", "ls-remote", repo, ref, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=120).splitlines()
    if len(lines) != 1 or not SHA.fullmatch(lines[0].split()[0]):
        raise ValueError("Cannot resolve source: " + repo + " " + ref)
    return lines[0].split()[0]


def resolve_refs(refs, resolved=None):
    """Resolve each unique Git reference once, with bounded network concurrency."""
    resolved = dict(resolved or {})
    pending = list(dict.fromkeys(ref for ref in refs if ref not in resolved))
    if pending:
        with concurrent.futures.ThreadPoolExecutor(max_workers=NETWORK_WORKERS) as pool:
            resolved.update(zip(pending, pool.map(lambda ref: resolve(*ref), pending)))
    return resolved


def parse_feeds(content):
    result = []
    for line in content.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 3 or parts[0] not in ("src-git", "src-git-full"):
            raise ValueError("Unsupported feed declaration: " + line)
        kind, name, location = parts
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError("Invalid feed name")
        if "^" in location:
            repo, commit = location.split("^", 1)
            branch = None
        elif ";" in location:
            repo, branch = location.split(";", 1)
            commit = None
        else:
            repo, branch, commit = location, None, None
        if not repo.startswith("https://"):
            raise ValueError("Feeds must use HTTPS")
        result.append(dict(kind=kind, name=name, repository=repo, branch=branch, commit=commit))
    if len({f["name"] for f in result}) != len(result):
        raise ValueError("Duplicate feed names")
    return result


def latest_xray_release():
    releases = json.loads(request("https://api.github.com/repos/XTLS/Xray-core/releases?per_page=100"))
    release = max((r for r in releases if not r["draft"] and r.get("published_at")),
                  key=lambda r: (r["published_at"], r["id"]), default=None)
    if release is None:
        raise ValueError("No published Xray release found")
    return release


def xray_lock(arch, release=None):
    asset_name = {'x86_64': 'Xray-linux-64.zip', 'aarch64': 'Xray-linux-arm64-v8a.zip'}[arch]
    release = latest_xray_release() if release is None else release
    asset = next((a for a in release["assets"] if a["name"] == asset_name and a["state"] == "uploaded"), None)
    if not asset or not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""):
        raise ValueError("Latest Xray asset is absent or has no SHA256; refusing an older/unchecked binary")
    tag = release["tag_name"]
    if not re.fullmatch(r"[A-Za-z0-9._+-]+", tag):
        raise ValueError("Invalid Xray tag")
    return dict(tag=tag, version=tag.removeprefix("v"), asset=asset_name, asset_id=asset["id"], sha256=asset["digest"][7:])


def checkout(repo, commit, dest):
    dest = Path(dest)
    if os.path.lexists(dest):
        raise FileExistsError("Checkout destination already exists: " + str(dest))
    dest.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    with tempfile.TemporaryDirectory(prefix="." + dest.name + "-", dir=dest.parent) as temporary:
        tree = Path(temporary) / "source"
        git = ("git", "-C", str(tree))
        run("git", "init", "-q", str(tree))
        run(*git, "remote", "add", "origin", repo)
        run(*git, "fetch", "--depth=1", "--no-tags", "origin", commit, env=env)
        run(*git, "checkout", "-q", "--detach", "FETCH_HEAD")
        if run(*git, "rev-parse", "HEAD") != commit:
            raise ValueError("Source checkout differs from build plan")
        tree.rename(dest)


def checkout_locked(args):
    lock = read_lock(args.lock)
    if lock["source"]["commit"] != args.commit:
        raise ValueError("Source commit does not match the build plan")
    if lock["fingerprint"] != args.fingerprint:
        raise ValueError("Build fingerprint changed after planning")
    checkout(lock["source"]["repository"], lock["source"]["commit"], Path(args.source))
