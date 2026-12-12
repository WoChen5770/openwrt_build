import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parents[2]
SHA = re.compile(r"^[0-9a-f]{40}$")
NETWORK_WORKERS = 4
CI_INPUTS = ("Config", "Scripts", ".github", ".gitattributes")
FIRMWARE_INPUTS = (
    ".gitattributes", "Scripts/builder/common.py", "Scripts/builder/config.py",
    "Scripts/builder/plugins.py", "Scripts/builder/defaults.py", "Scripts/builder/patches.py",
    "Scripts/builder/baseline.py", "Scripts/builder/pipeline.py", "Scripts/builder/sources.py",
    "Scripts/compile.sh", "Scripts/install-dependencies.sh",
)


GENERATED_DIRS = {".git", ".state", "out", "logs", "__pycache__", "openwrt", "tests"}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def update_file_hash(digest, path):
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)


def file_hash(path):
    digest = hashlib.sha256()
    update_file_hash(digest, path)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_lock(path):
    lock = read_json(path)
    if not isinstance(lock, dict) or lock.get("fingerprint") != fingerprint(
            {key: value for key, value in lock.items() if key != "fingerprint"}):
        raise ValueError("Build lock contents do not match their fingerprint: " + str(path))
    return lock


def read_toml(path):
    with Path(path).open("rb") as stream:
        return tomllib.load(stream)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="." + path.name + "-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def run(*args, cwd=None, env=None, timeout=600):
    try:
        return subprocess.check_output(args, cwd=cwd, env=env, encoding="utf-8", errors="replace", timeout=timeout).strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        # Captured stdout often contains the useful feeds/make diagnostic.
        if error.output:
            output = error.output
            if isinstance(output, bytes):
                output = output.decode("utf-8", errors="replace")
            print(output, flush=True)
        raise


def read_plugin_lock(tree, lock, identity):
    plugins = read_json(tree / '.plugin-lock.json')
    if (plugins['plan'] != lock['fingerprint'] or fingerprint(plugins) != identity['plugin_fingerprint']):
        raise ValueError('Plugin lock does not match this build')
    return plugins
