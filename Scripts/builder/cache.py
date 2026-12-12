import hashlib
import json
import os
from pathlib import Path
import re
import shutil

from .common import ROOT, file_hash, fingerprint, read_json, read_lock, read_plugin_lock, run, update_file_hash, write_json
from .config import merge_config, profile_platform


def ccache_group(name, profile, platform=None):
    # The same compatibility group also identifies the shared toolchain cache.
    platform = profile_platform(profile) if platform is None else platform
    group = "-".join((profile["source"], platform["target"], platform["subtarget"])).replace("_", "-")
    if not isinstance(group, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", group):
        raise ValueError("Invalid ccache group: " + name)
    return group


TOOLCHAIN_CONFIG_PREFIXES = (
    "TARGET_", "GCC_", "BINUTILS_", "LIBC_", "MUSL_", "UCLIBC_", "GLIBC_",
    "USE_", "TOOLCHAIN_", "ARCH_", "CPU_", "LINUX_",
    "KERNEL_GIT_", "TESTING_KERNEL", "EXTERNAL_KERNEL_TREE", "EXTERNAL_TOOLCHAIN",
    "SOFT_FLOAT", "HAS_FPU",
)


TOOLCHAIN_CONFIG_EXCLUDES = (
    "TARGET_DEVICE", "TARGET_PROFILE", "TARGET_ALL_PROFILES",
    "TARGET_MULTI_PROFILE", "TARGET_PER_DEVICE", "TARGET_ROOTFS",
    "TARGET_IMAGES", "TARGET_INITRAMFS", "TARGET_KERNEL",
)


TOOLCHAIN_CONFIG_OPTIONS = {
    "BPF_TOOLCHAIN_BUILD_LLVM", "BPF_TOOLCHAIN_HOST_PATH",
    "BRCMSMAC_USE_FW_FROM_WL", "BUILD_ALL_HOST_TOOLS", "BUILD_BINDGEN", "BUILDBOT",
    "CCACHE", "DWARVES", "EFI_IMAGES", "GDB", "NASM", "SDK", "PACKAGE_kmod-b43",
    "EXTRA_GCC_CONFIG_OPTIONS", "EXTRA_OPTIMIZATION", "EXTRA_TARGET_ARCH", "EXTRA_TARGET_ARCH_NAME",
    "INSTALL_GCCGO", "INSTALL_GFORTRAN", "MIPS64_ABI", "mips64", "mips64el", "powerpc64",
    "RUST_SCCACHE", "RUST_TOOLCHAIN_HOST_PATH",
    "TARGET_INITRAMFS_COMPRESSION_BZIP2", "TARGET_INITRAMFS_COMPRESSION_LZ4", "TARGET_INITRAMFS_COMPRESSION_LZO",
}


def toolchain_config(values):
    """Keep only settings that can affect host tools or the target toolchain."""
    return {key: value for key, value in values.items()
            if key in TOOLCHAIN_CONFIG_OPTIONS or (key.startswith(TOOLCHAIN_CONFIG_PREFIXES)
                                                   and not key.startswith(TOOLCHAIN_CONFIG_EXCLUDES)
                                                   and "_DEVICE_" not in key)}


def assign_cache_writers(matrix, locks):
    platforms, writers = {}, {}
    for item in matrix:
        name = item["profile"]
        profile, selected = locks[name]["profile"], locks[name]["platform"]
        group = ccache_group(name, profile, selected)
        platform = (profile["source"], selected["target"], selected["subtarget"])
        if platforms.setdefault(group, platform) != platform:
            raise ValueError("A ccache group must use the same source and platform: " + group)
        item["ccache_group"] = group
        item["toolchain_group"] = group
        item["ccache_enabled"] = locks[name]["config"].get("CCACHE") == "y"
        if item["ccache_enabled"] and (group not in writers or name < writers[group]):
            writers[group] = name
    for item in matrix:
        item["ccache_write"] = item["profile"] == writers.get(item["ccache_group"])


def cache_source_inputs(tree, paths):
    # Hash tracked contents, including local patches, but not generated conf/.o files.
    files = run("git", "ls-files", "--stage", "-z", "--", *paths, cwd=tree).split("\0")
    digest = hashlib.sha256()
    for entry in sorted(filter(None, files)):
        _, name = entry.split("\t", 1)
        path = tree / name
        digest.update(entry.encode() + b"\0")
        if path.is_symlink():
            digest.update(os.readlink(path).encode() + b"\0")
            if not path.resolve().is_relative_to(tree.resolve()):
                raise ValueError("Cache input symlink escapes source: " + name)
        if not path.is_file():
            digest.update(b"missing\0")
            continue
        digest.update(str(path.stat().st_mode & 0o111).encode() + b"\0")
        update_file_hash(digest, path)
        digest.update(b"\0")
    if not any(files):
        raise ValueError("No tracked source files for cache fingerprint")
    return digest.hexdigest()


def kernel_patchver(tree, target, subtarget, values=None):
    """Resolve literal versions; use the conservative cache path for Make logic."""
    selected = "KERNEL_TESTING_PATCHVER" if values and values.get("TESTING_KERNEL") == "y" else "KERNEL_PATCHVER"
    version = None
    for relative in (target + "/Makefile", target + "/" + subtarget + "/target.mk"):
        path = tree / relative
        if not path.is_file():
            continue
        conditional_depth = 0
        for line in path.read_text().splitlines():
            code = line.split("#", 1)[0].strip()
            if re.match(r"(?:ifeq|ifneq|ifdef|ifndef)\b", code):
                conditional_depth += 1
            elif re.match(r"endif\b", code):
                conditional_depth = max(0, conditional_depth - 1)
            elif re.match(r"(?:override\s+)?define\s+" + selected + r"\b", code):
                return None
            match = re.match(r"(?:(?:override|export)\s+)*" + selected + r"\s*([?:+!])?=\s*(.*?)\s*$", code)
            if not match or (match[1] == "?" and version is not None):
                continue
            if conditional_depth or match[1] in ("+", "!") or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", match[2]):
                return None
            version = match[2]
    return version


def toolchain_source_paths(tree, target, subtarget, values=None):
    paths = ["tools", "toolchain", "include", "config", "scripts", "Makefile", "rules.mk",
             "target/linux/Makefile", target + "/Makefile", target + "/" + subtarget + "/target.mk"]
    generic = "target/linux/generic"
    patchver = kernel_patchver(tree, target, subtarget, values)
    if not patchver:
        return paths + [generic]
    paths += [generic + "/Makefile", generic + "/kernel-" + patchver,
              generic + "/config-" + patchver, generic + "/config-default", generic + "/config-filter"]
    for name in ("backport", "pending", "hack"):
        versioned = generic + "/" + name + "-" + patchver
        paths.append(versioned if (tree / versioned).is_dir() else generic + "/" + name)
    for name in ("files", "files-" + patchver):
        path = generic + "/" + name
        if (tree / path).is_dir():
            paths.append(path)
    return paths


def cache_keys(lock, tree, host):
    values = merge_config([(tree / ".config").read_text()])
    if not values:
        raise ValueError("Cache planning requires the expanded build configuration")
    profile = lock["profile"]
    platform = lock["platform"]
    group = ccache_group(lock["profile_id"], profile, platform)
    target = "target/linux/" + platform["target"]
    platform_files = (target + "/Makefile", target + "/" + platform["subtarget"] + "/target.mk")
    missing = [path for path in platform_files if not (tree / path).is_file()]
    if missing:
        raise ValueError("Toolchain cache input is missing: " + ", ".join(missing))
    selected = toolchain_config(values)
    if not selected:
        raise ValueError("Toolchain cache planning found no target/toolchain configuration")
    # Toolchain kernel headers use their own patches; device DTS, image and kernel
    # configuration changes must not invalidate the shared toolchain cache.
    paths = toolchain_source_paths(tree, target, platform["subtarget"], values)
    if "target/linux/generic" in paths:
        # Unknown Make expressions can select a kernel through any option.
        # Hash all expanded selections as well as all generic kernel sources.
        selected = values
    source_hash = cache_source_inputs(tree, paths)
    foundation = dict(cache_group=group,
                      source={k: lock["source"][k] for k in ("repository", "branch")},
                      platform=(platform["target"], platform["subtarget"]),
                      config=selected, source_hash=source_hash,
                      host=host, directory=str(tree.resolve()))
    toolchain_key = "toolchain-v2-Linux-ubuntu24-" + group + "-" + fingerprint(foundation)[:24]
    # Package host tools retain their feed, overlay, configuration and recipe guards.
    scripts = {str(path.relative_to(ROOT)): file_hash(path)
               for path in sorted((ROOT / "Scripts").rglob("*"))
               if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store" and path.suffix != ".pyc"}
    plugins = read_plugin_lock(tree, lock, read_json(tree / '.build-identity.json'))
    packages = dict(versions=plugins['versions'], recipes_added=plugins['recipes'], toolchain_key=toolchain_key,
                    feeds=lock["source"]["feeds"],
                    packages={name: lock['packages'][name] for name in plugins['versions']['commits']},
                    config=values, recipes=run("git", "rev-parse", "HEAD:package", cwd=tree), scripts=scripts)
    hostpkg_key = "hostpkg-v2-Linux-ubuntu24-" + lock["profile_id"] + "-" + fingerprint(packages)[:24]
    return dict(toolchain_key=toolchain_key, hostpkg_key=hostpkg_key)


def cache_plan(args):
    lock, tree = read_lock(args.lock), Path(args.source)
    # Arbitrary private hooks can alter build inputs outside the tracked recipe set.
    enabled = not (ROOT / "Scripts/PRIVATE.sh").is_file()
    keys = dict(toolchain_key="", hostpkg_key="")
    if enabled:
        installed = run("dpkg-query", "-W", "-f=${Package}=${Version}\n")
        host = dict(image=os.environ.get("ImageVersion", "unknown"), compiler=run("gcc", "--version"),
                    linker=run("ld", "--version"),
                    packages="\n".join(sorted(installed.splitlines())),
                    dependencies=file_hash(ROOT / "Scripts/install-dependencies.sh"))
        keys = cache_keys(lock, tree, host)
    result = dict(**keys, enabled=str(enabled).lower())
    with open(args.github_output, "a") as output:
        for key, value in result.items():
            output.write(key + "=" + value + "\n")
    write_json(ROOT / "logs/cache-plan.json", result)
    print(json.dumps(result))


def refresh_toolchain_cache(tree):
    for root in (tree / "staging_dir").glob("*"):
        if root.is_symlink() or not root.is_dir() or not root.name.startswith(("host", "toolchain-")):
            continue
        for stamp in root.rglob("stamp"):
            if stamp.is_dir():
                for path in stamp.rglob("*"):
                    if path.is_file() and not path.is_symlink():
                        path.touch()
    (tree / "tmp").mkdir(exist_ok=True)
    (tree / "tmp/.build").write_text("1\n")


def remove_path(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def clear_target_outputs(tree):
    # `make clean` also deletes staging_dir, including the restored host,
    # hostpkg and toolchain caches. Remove only outputs that are unsafe to reuse.
    for relative in ("build_dir", "bin", "staging_dir/packages", ".build-complete.json"):
        remove_path(tree / relative)
    for path in (tree / "staging_dir").glob("target-*"):
        remove_path(path)


def cache_refresh(args):
    tree = Path(args.source).resolve()
    refresh_toolchain_cache(tree)
    clear_target_outputs(tree)
