import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .common import ROOT, SHA, run


def apply_source_patches(tree, patches):
    for name in patches:
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or relative.parts[:2] != ("Scripts", "Patches"):
            raise ValueError("Invalid source patch path")
        path = ROOT / relative
        if not path.is_file():
            raise ValueError("Source patch is missing: " + name)
        print("Applying source patch: " + name, flush=True)
        run("patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", str(path), cwd=tree)


def makefile_value(content, name, filename="ustream-ssl Makefile"):
    match = re.search(r"(?m)^" + re.escape(name) + r"\s*(?::|\?)?=\s*(.*?)\s*$", content)
    if not match or not match.group(1):
        raise ValueError(filename + " missing " + name)
    return match.group(1).strip()


def c_function_body(source, name):
    match = re.search(r"(?ms)^static int " + re.escape(name) + r"\([^\n]*\)\s*\n\{(.*?)^\}", source)
    if not match:
        raise ValueError("ustream-ssl source missing " + name + "()")
    return match.group(1)


def ustream_ssl_write_is_fixed(source):
    body = c_function_body(source, "ustream_ssl_write")
    loop = re.search(r"\bwhile\s*\(\s*(written|done)\s*<\s*len\s*\)", body)
    return bool(loop and re.search(r"\breturn\s+" + loop.group(1) + r"\s*;", body))


def ustream_ssl_write_patch(source):
    """Select the partial-write patch matching the upstream write implementation."""
    if ustream_ssl_write_is_fixed(source):
        return None
    body = c_function_body(source, "ustream_ssl_write")
    if "pending_write" in body:
        name = "ustream-ssl-partial-write.patch"
    elif re.search(r"\breturn\s+__ustream_ssl_write\(us,\s*buf,\s*len\);", body):
        name = "ustream-ssl-partial-write-modern.patch"
    else:
        raise ValueError("ustream-ssl write implementation changed upstream; update the partial-write patches")
    patch = ROOT / "Scripts/Patches" / name
    if not patch.is_file():
        raise ValueError("ustream-ssl partial-write patch is missing: " + name)
    return patch


def fetch_ustream_ssl_source(tree, makefile_text):
    download_mk = tree / "include/download.mk"
    if not download_mk.is_file():
        raise ValueError("ustream-ssl source metadata missing: include/download.mk")
    project_git = makefile_value(download_mk.read_text(), "PROJECT_GIT", "include/download.mk").rstrip("/")
    source_url = makefile_value(makefile_text, "PKG_SOURCE_URL")
    source_url = source_url.replace("$(PROJECT_GIT)", project_git).replace("${PROJECT_GIT}", project_git)
    if "$(" in source_url or "${" in source_url:
        raise ValueError("Cannot resolve ustream-ssl source URL: " + source_url)
    if not source_url.startswith("https://"):
        raise ValueError("ustream-ssl source URL must use HTTPS: " + source_url)
    source_proto = makefile_value(makefile_text, "PKG_SOURCE_PROTO")
    if source_proto != "git":
        raise ValueError("Unsupported ustream-ssl source protocol: " + source_proto)
    version = makefile_value(makefile_text, "PKG_SOURCE_VERSION")
    if not SHA.fullmatch(version):
        raise ValueError("ustream-ssl source version must be a full commit SHA: " + version)
    with tempfile.TemporaryDirectory(prefix="ustream-ssl-source-") as directory:
        repo = Path(directory)
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        run("git", "-C", str(repo), "init", "--quiet", env=env)
        run("git", "-C", str(repo), "remote", "add", "origin", source_url, env=env)
        run("git", "-C", str(repo), "fetch", "--quiet", "--depth=1", "--no-tags", "origin", version, env=env)
        files = run("git", "-C", str(repo), "ls-tree", "-r", "--name-only", "FETCH_HEAD").splitlines()
        if "ustream-ssl.c" not in files:
            raise ValueError("ustream-ssl source layout changed: ustream-ssl.c is missing")
        source = run("git", "-C", str(repo), "show", "FETCH_HEAD:ustream-ssl.c") + "\n"
    return source, version


def ustream_ssl_package_patches(patches, target):
    """Return existing package patches that modify ustream-ssl.c."""
    selected = []
    for patch in sorted(patches.glob("*.patch")):
        if patch.name == target.name or not patch.is_file():
            continue
        content = patch.read_text(encoding="utf-8", errors="replace")
        if re.search(r"(?m)^(?:diff --git a/ustream-ssl\.c b/ustream-ssl\.c|"
                     r"(?:---|\+\+\+) [ab]/ustream-ssl\.c(?:\s.*)?)$", content):
            selected.append(patch)
    return selected


def stage_ustream_ssl_write_patch(source, version, patches, target):
    """Replay package patches, then select and validate the project write fix."""
    with tempfile.TemporaryDirectory(prefix="ustream-ssl-patch-") as directory:
        source_dir = Path(directory)
        source_path = source_dir / "ustream-ssl.c"
        source_path.write_text(source, encoding="utf-8")
        # Keep patch paths relative to this temporary tree even if the system
        # temporary directory happens to be nested inside another Git repo.
        run("git", "init", "--quiet", cwd=source_dir)
        # OpenWrt applies package patches before our lexicographically last 900 patch.
        for package_patch in ustream_ssl_package_patches(patches, target):
            print("Applying existing ustream-ssl package patch: " + package_patch.name, flush=True)
            try:
                run("git", "apply", "--check", "--whitespace=nowarn", "--include=ustream-ssl.c",
                    "-p1", str(package_patch), cwd=source_dir)
                run("git", "apply", "--whitespace=nowarn", "--include=ustream-ssl.c",
                    "-p1", str(package_patch), cwd=source_dir)
            except subprocess.CalledProcessError:
                raise ValueError("ustream-ssl " + version + " no longer accepts existing package patch " +
                                 package_patch.name) from None
        patch = ustream_ssl_write_patch(source_path.read_text(encoding="utf-8"))
        if patch is None:
            target.unlink(missing_ok=True)
            print("Skipping ustream-ssl write fix: upstream " + version +
                  " and its package patches already flush partial writes", flush=True)
            return
        try:
            run("git", "apply", "--check", "--whitespace=nowarn", "-p1", str(patch), cwd=source_dir)
            run("git", "apply", "--whitespace=nowarn", "-p1", str(patch), cwd=source_dir)
        except subprocess.CalledProcessError:
            raise ValueError("ustream-ssl " + version +
                             " changed and " + patch.name + " no longer applies; update that patch") from None
        if not ustream_ssl_write_is_fixed(source_path.read_text(encoding="utf-8")):
            raise ValueError("ustream-ssl " + version + " and " + patch.name +
                             " do not produce the expected partial-write fix")
    patches.mkdir(exist_ok=True)
    shutil.copyfile(patch, target)
    print("Staging ustream-ssl package patch: " + target.name + " for " + version, flush=True)


def apply_ustream_ssl_write_patch(tree):
    """Validate and stage the partial-write fix across ustream-ssl updates."""
    package = tree / "package/libs/ustream-ssl"
    makefile = package / "Makefile"
    if not makefile.is_file():
        raise ValueError("ustream-ssl package recipe is missing")
    source, version = fetch_ustream_ssl_source(tree, makefile.read_text())
    patches = package / "patches"
    target = patches / "900-flush-partial-ssl-writes.patch"
    stage_ustream_ssl_write_patch(source, version, patches, target)


def apply_kernel_config(tree, profile):
    """Scoped platform BPF settings required by the 7DR7299 reference builds."""
    specification = profile.get("kernel_config")
    if not specification:
        return
    relative = Path(specification["path"])
    if relative.is_absolute() or ".." in relative.parts or relative.parts[:2] != ("target", "linux"):
        raise ValueError("Invalid kernel config path")
    path = tree / relative
    if not path.is_file():
        raise ValueError("Kernel config changed upstream: " + str(relative))
    options = specification["options"]
    if any(not re.fullmatch(r"[A-Z0-9_]+", key) or value not in ("y", "m", "n") for key, value in options.items()):
        raise ValueError("Invalid kernel config option")
    lines = []
    for line in path.read_text().splitlines():
        match = re.fullmatch(r"(?:CONFIG_([^=]+)=.*|# CONFIG_(\S+) is not set)", line)
        if not match or (match[1] or match[2]) not in options:
            lines.append(line)
    lines.extend(f"# CONFIG_{key} is not set" if value == "n" else f"CONFIG_{key}={value}"
                 for key, value in sorted(options.items()))
    path.write_text("\n".join(lines) + "\n")
