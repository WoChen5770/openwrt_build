from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import re
import shutil
import tarfile
import tempfile

from .baseline import audit, delta
from .common import ROOT, file_hash, read_json, read_lock, read_plugin_lock, run, write_json
from .config import merge_config, profile_platform, serialize_config, validate_config
from .fingerprints import config_marker, firmware_marker, source_marker


def image_manifest(target, profile, profile_id=None, platform=None):
    platform = platform or profile_platform(profile)
    manifests = sorted(p for p in target.glob("*.manifest") if p.is_file())
    device_suffix = "-" + platform["device"] + ".manifest"
    platform_suffix = "-" + platform["target"] + "-" + platform["subtarget"]
    # Older CI exported PROFILE, which upstream used as a manifest suffix.
    # Match only this locked profile, then the normal target-wide manifest.
    suffixes = [device_suffix]
    if profile_id:
        suffixes.append(platform_suffix + "-" + profile_id + ".manifest")
    suffixes.append(platform_suffix + ".manifest")
    candidates = []
    for suffix in suffixes:
        candidates = [p for p in manifests if p.name.endswith(suffix)]
        if candidates:
            break
    if len(candidates) != 1:
        found = ", ".join(p.name for p in manifests) or "none"
        raise ValueError("Expected one matching package manifest; found: " + found)
    return candidates[0]


def validate_image_packages(target, profile, profile_id=None, platform=None):
    manifest = image_manifest(target, profile, profile_id, platform)
    print("Package manifest found: " + manifest.name)
    return manifest


def fit_device_images(target, platform, label, recovery_endings=("-initramfs-recovery.itb", "-recovery.itb")):
    images = []
    available = sorted(path for path in target.glob("*.itb") if path.is_file())
    # Final filenames include OpenWrt's squashfs/initramfs prefixes.
    suffixes = {"sysupgrade": ("-squashfs-sysupgrade.itb", "-sysupgrade.itb"),
                "recovery": tuple(recovery_endings)}
    for kind, endings in suffixes.items():
        candidates = [path for path in available
                      if any(path.name.endswith("-" + platform["device"] + ending) for ending in endings)]
        if len(candidates) != 1:
            matched = ", ".join(path.name for path in candidates) or "none"
            found = ", ".join(path.name for path in available) or "none"
            raise ValueError(
                f"Expected one {label} {kind}.itb image; matched {len(candidates)}: {matched}; available: {found}")
        images.extend(candidates)
    return images


def validate_jdcloud_sysupgrade(path, tree, compression="lzma"):
    # Check the shipped FIT, not just the source recipe; never enlarge the kernel slot.
    if compression not in ("lzma", "gzip"):
        raise ValueError("Invalid RE-CS-06 kernel compression")
    with tempfile.TemporaryDirectory(prefix="owrt-kernel-check-") as temporary:
        kernel = Path(temporary) / "kernel.itb"
        with tarfile.open(path) as archive:
            members = [m for m in archive.getmembers() if m.isfile() and m.name.endswith("/kernel")]
            if len(members) != 1:
                raise ValueError("Expected one RE-CS-06 sysupgrade kernel")
            size = members[0].size
            limit = 7168 * 1024
            if not 0 < size <= limit:
                raise ValueError(f"RE-CS-06 FIT kernel exceeds 7 MiB or is empty: {size} bytes")
            with archive.extractfile(members[0]) as source, kernel.open("wb") as destination:
                shutil.copyfileobj(source, destination)
        listing = run(str(tree / "staging_dir/host/bin/mkimage"), "-l", str(kernel))
        compressions = re.findall(r"(?m)^\s*Compression:\s*(.+?)\s*$", listing)
        if not listing.startswith("FIT description:") or not compressions or compressions[0] != compression + " compressed":
            raise ValueError(f"Expected a {compression.upper()}-compressed RE-CS-06 FIT kernel")
    print(f"RE-CS-06 FIT kernel verified: {size} / {limit} bytes; {compression.upper()}")


def validate_mtk_sysupgrade(path):
    # Inspect the actual SquashFS, not just Kconfig or the package manifest.
    with tempfile.TemporaryDirectory(prefix="owrt-image-check-") as temporary:
        root = Path(temporary) / "root.squashfs"
        with tarfile.open(path) as archive:
            members = [m for m in archive.getmembers() if m.isfile() and m.name.endswith("/root")]
            if len(members) != 1:
                raise ValueError("Expected one sysupgrade root filesystem")
            with archive.extractfile(members[0]) as source, root.open("wb") as destination:
                shutil.copyfileobj(source, destination)
        listing = run("unsquashfs", "-ll", str(root))
    files = {line.split(None, 5)[-1].removeprefix("squashfs-root/")
             for line in listing.splitlines() if line.startswith("-") and len(line.split(None, 5)) >= 6}
    required = {
        "lib/wifi/mtwifi.uc", "lib/wifi/mtwifi.sh", "lib/netifd/wireless/mtwifi.sh",
        "usr/share/ucode/mtwifi/driver.uc", "usr/lib/ucode/datconf.so",
        "usr/lib/ucode/l1parser.so", "usr/lib/ucode/iwinfo.so",
        "usr/share/luci-app-mtwifi-cfg/wireless-mtk.js", "etc/modules.d/mt_wifi",
        "lib/firmware/WIFI_RAM_CODE_MT7986.bin",
    }
    missing = sorted(required - files)
    for module in ("mt_wifi.ko", "conninfra.ko", "mtk_warp.ko"):
        if not any(p.startswith("lib/modules/") and p.endswith("/" + module) for p in files):
            missing.append(module)
    if missing:
        raise ValueError("MTK wireless files missing from image: " + ", ".join(missing))


def manifest_summary(manifest):
    kernel = None
    luci = set()
    for line in Path(manifest).read_text().splitlines():
        fields = line.split()
        if len(fields) < 3 or fields[1] != "-":
            continue
        name = fields[0]
        if name == "kernel":
            kernel = fields[2]
        elif name.startswith(("luci-app-", "luci-theme-")):
            luci.add(name)
    return dict(kernel=kernel, luci=sorted(luci))


def release_notes(lock, identity=None, config_name="Config-*.config", manifest=None):
    profile, values, source = lock["profile"], lock["defaults"], lock["source"]
    platform = lock.get("platform") or profile_platform(profile)
    label = profile.get("display_name", lock["profile_id"])
    repository = source["repository"].removesuffix(".git")
    notes = "ImmortalWrt · " + label + "\n\n"
    if identity:
        notes += "构建：`" + identity["repository_owner"] + "` · 北京时间 `" + identity["build_date"] + "`（编译开始）。\n\n"
    notes += "### 开始使用\n\n| 项目 | 默认设置 |\n| :--- | :--- |\n"
    notes += "| 管理入口 | `" + values["lan_ip"] + "` · HTTP / HTTPS |\n"
    notes += "| 登录 | `root` · " + ("已设密码" if values.get("root_password_hash") else "空密码") + " |\n"
    theme = "`" + values["theme"] + "`" if values.get("theme") else "沿用上游"
    notes += "| 界面 | " + theme + (" · 简体中文" if values.get("language_zh_cn") else "") + " |\n"
    notes += "| 主机名 | `" + values["hostname"] + "` |\n"
    if values.get("wireless", platform["target"] != "x86"):
        notes += "| Wi-Fi | `" + values["wifi_ssid"] + "` · `" + values["wifi_password"] + "` |\n"
    else:
        notes += "\n本机型无内置无线，不生成热点。\n"
    notes += "\n> 首次登录请修改默认密码。只刷匹配机型与分区的镜像；sysupgrade 不代表适用于原厂首次刷入，勿强刷。\n"
    if manifest:
        summary = manifest_summary(manifest)
        notes += "\n### 固件摘要\n\n| 项目 | 内容 |\n| :--- | :--- |\n"
        notes += "| 内核版本 | `" + (summary["kernel"] or "未识别") + "` |\n"
        notes += "| LuCI 应用 / 主题 | " + str(len(summary["luci"])) + " 项 |\n"
        if summary["luci"]:
            notes += ("\n<details>\n<summary>LuCI 应用与主题</summary>\n\n"
                      + "\n".join("- `" + name + "`" for name in summary["luci"])
                      + "\n\n</details>\n")
    if warning := profile.get('release_warning'):
        notes += "\n> " + warning.replace('{compression}', profile.get('kernel_compression', '').upper()) + "\n"
    notes += "\n<details>\n<summary>源码与文件</summary>\n\n"
    notes += "源码：[" + source["branch"] + " · " + source["commit"][:7] + "](" + repository + "/commit/" + source["commit"] + ")。\n\n"
    notes += "校验：`sha256sums` · 完整配置：`" + config_name + "` · 包清单：`*.manifest` · 上游差异：`package-audit.json` · 构建记录：`build-info.json`。\n\n"
    notes += "其余构建诊断保存在 Actions 的 logs 附件中。\n\n</details>\n\n"
    notes += "<!-- build-fingerprint:" + lock["fingerprint"] + " -->\n"
    if 'plugin_lock' in lock:
        versions = json.dumps(lock['plugin_lock']['versions'], sort_keys=True, separators=(',', ':'))
        notes += '<!-- plugin-versions:' + versions + ' -->\n'
    if "firmware_fingerprint" in lock:
        notes += firmware_marker(lock["firmware_fingerprint"]) + "\n"
    notes += "<!-- build-ci:" + lock["ci_hash"] + " -->\n"
    notes += config_marker(lock["config"]) + "\n"
    return notes + source_marker(source) + "\n"


def collect(args):
    lock = read_lock(args.lock)
    tree = Path(args.source)
    output = Path(args.output_dir).resolve()
    if output.is_symlink() or (output.exists() and (not output.is_dir() or any(output.iterdir()))):
        raise ValueError("Collection output must be an empty directory")
    profile = lock["profile"]
    platform = lock.get("platform") or profile_platform(profile)
    target = tree / "bin/targets" / platform["target"] / platform["subtarget"]
    actual = (tree / ".config").read_text()
    upstream = merge_config([(tree / ".upstream.config").read_text()])
    validate_config(lock["profile_id"], profile, actual, delta(lock, upstream))
    identity = read_json(tree / ".build-identity.json")
    if identity["profile_id"] != lock["profile_id"]:
        raise ValueError("Build identity profile mismatch")
    if (identity.get("fingerprint") != lock["fingerprint"]
            or identity.get("source_commit") != lock["source"]["commit"]):
        raise ValueError("Build identity does not match the locked source and configuration")
    plugins = read_plugin_lock(tree, lock, identity)
    completion = tree / ".build-complete.json"
    if not completion.is_file() or read_json(completion) != identity:
        raise ValueError("No successful compilation for this build. Run Scripts/compile.sh after prepare.")
    manifest = validate_image_packages(target, profile, lock["profile_id"], platform)
    audit(lock, tree, actual, manifest)
    check = profile.get('image_check')
    fit_images = None
    if check == 'fit-pair':
        fit_images = fit_device_images(target, platform, profile['display_name'])
    elif check in ('emmc-fit', 'mtwifi-sysupgrade'):
        sysupgrades = list(target.glob('*' + platform['device'] + '*sysupgrade*.bin'))
        if len(sysupgrades) != 1:
            raise ValueError('Expected one sysupgrade image for ' + lock['profile_id'])
        if check == 'emmc-fit':
            validate_jdcloud_sysupgrade(sysupgrades[0], tree, profile.get('kernel_compression', 'lzma'))
        else:
            validate_mtk_sysupgrade(sysupgrades[0])
    elif check is not None:
        raise ValueError('Unknown image check: ' + check)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="." + output.name + "-", dir=output.parent) as temporary:
        staged = Path(temporary)
        provenance = {**lock, 'plugin_lock': plugins, 'package_candidates': lock['packages'],
                      'packages': {name: {**lock['packages'][name], 'commit': sha}
                                   for name, sha in plugins['versions']['commits'].items()}}
        if 'xray' in plugins['versions']:
            provenance['xray'] = plugins['versions']['xray']
        collect_assets(provenance, tree, staged, target, manifest, identity, fit_images)
        staged.replace(output)


def collect_assets(lock, tree, output, target, manifest, identity, fit_images):
    """Assemble and checksum a complete release in its temporary output directory."""
    profile = lock["profile"]
    platform = lock.get("platform") or profile_platform(profile)
    variant = "-" + profile.get("kernel_compression", "lzma") if profile.get("image_check") == "emmc-fit" else ""
    stamp = lock["profile_id"] + variant + "-" + identity["build_date"] + "-r" + identity["run_id"] + "-" + identity["run_attempt"]
    diagnostics = ROOT / "logs/metadata"
    diagnostics.mkdir(parents=True, exist_ok=True)
    images = []
    for path in sorted(target.iterdir()):
        if not path.is_file():
            continue
        is_image = platform["device"] in path.name and path.name.endswith(IMAGE_EXTENSIONS) and (
            any(s in path.name for s in ("sysupgrade", "factory", "initramfs")) or
            (platform["target"] == "x86" and re.search(r"\.(img(?:\.gz)?|vmdk|vdi|qcow2)$", path.name)))
        if fit_images is not None:
            is_image = path in fit_images
        if is_image:
            if path.is_symlink() or path.stat().st_size == 0:
                raise ValueError("Firmware image must be a nonempty regular file: " + path.name)
            name = dated_filename(path.name, stamp)
            shutil.copy2(path, output / name)
            images.append(name)
        elif path.name.endswith((".buildinfo", ".json")):
            shutil.copy2(path, diagnostics / path.name)
    if not images:
        raise ValueError("No matching firmware images produced")
    config_name = "Config-" + stamp + ".config"
    shutil.copy2(tree / ".config", output / config_name)
    shutil.copy2(manifest, output / (stamp + ".manifest"))
    shutil.copy2(tree / ".package-audit.json", output / "package-audit.json")
    (diagnostics / "config.seed").write_text(serialize_config(lock["config"]))
    (diagnostics / "config.diff").write_text(run("./scripts/diffconfig.sh", cwd=tree) + "\n")
    assets = sorted(p.name for p in output.iterdir()) + ["build-info.json", "sha256sums"]
    info = {**{k: v for k, v in lock.items() if k not in ("config", "requested_packages")}, **identity,
            "images": images, "release_assets": assets,
            "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")}
    write_json(output / "build-info.json", info)
    (output / "release-notes.md").write_text(release_notes(lock, identity, config_name, manifest))
    checksums = []
    for name in sorted(assets):
        path = output / name
        if name != "sha256sums":
            checksums.append(file_hash(path) + "  " + path.name + "\n")
    (output / "sha256sums").write_text("".join(checksums))


IMAGE_EXTENSIONS = (".img.gz", ".tar.gz", ".bin", ".itb", ".img", ".vmdk", ".vdi", ".qcow2",
                    ".tar", ".ubi", ".trx", ".chk", ".elf", ".uImage", ".fit")


def dated_filename(name, stamp):
    # Keep multi-part image extensions intact, e.g. .img.gz and .tar.gz.
    suffix = "".join(Path(name).suffixes)
    # Some source names contain dots in version numbers; only use known endings.
    ending = next((s for s in IMAGE_EXTENSIONS if name.endswith(s)), suffix)
    return name[:-len(ending)] + "-" + stamp + ending if ending else name + "-" + stamp
