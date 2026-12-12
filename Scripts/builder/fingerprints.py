import hashlib
import os
from pathlib import Path

from .common import CI_INPUTS, GENERATED_DIRS, ROOT, fingerprint, update_file_hash


def input_hash(inputs):
    files = []
    for relative in inputs:
        root = ROOT / relative
        if root.is_file():
            files.append(root)
        elif root.is_dir():
            for current, directories, names in os.walk(root, followlinks=False):
                directories[:] = [name for name in directories if name not in GENERATED_DIRS]
                files.extend(Path(current) / name for name in names
                             if name not in GENERATED_DIRS and name != ".DS_Store" and not name.endswith(".pyc")
                             and (Path(current) / name).is_file())
    digest = hashlib.sha256()
    for path in sorted(set(files)):
        rel = path.relative_to(ROOT)
        digest.update(str(rel).encode() + b"\0")
        update_file_hash(digest, path)
        digest.update(b"\0")
    return digest.hexdigest()


def ci_hash():
    return input_hash(CI_INPUTS)


def firmware_fingerprint(lock, shared_inputs):
    paths = list(lock["profile"].get("patches", []))
    paths.extend('Scripts/uci-defaults/' + name for name in lock['defaults']['uci_scripts'])
    if 'ustream-ssl' in lock['source'].get('adaptations', []):
        paths.extend(['Scripts/Patches/ustream-ssl-partial-write.patch',
                      'Scripts/Patches/ustream-ssl-partial-write-modern.patch'])
    if lock["defaults"].get("network_tuning"):
        paths.append("Scripts/Files/network-tuning.conf")
    if "xray_arch" in lock:
        paths.append("Scripts/Makefiles/xray-core-prebuilt.mk")

    inputs = {key: value for key, value in lock.items() if key != "ci_hash"}
    inputs["profile"] = {k: v for k, v in lock["profile"].items() if k != "release_warning"}
    inputs["packages"] = [(name, {key: value for key, value in package.items() if key not in ("profiles", "exclude")})
                          for name, package in lock["packages"].items()]
    return fingerprint(dict(inputs=inputs, shared=shared_inputs, files=input_hash(paths)))


def firmware_marker(digest):
    return "<!-- firmware-fingerprint:" + digest + " -->"


def source_marker(source):
    identity = {key: source[key] for key in ("repository", "branch", "commit")}
    return "<!-- build-source:" + fingerprint(identity) + " -->"


def config_marker(values):
    return "<!-- build-config:" + fingerprint(values) + " -->"
