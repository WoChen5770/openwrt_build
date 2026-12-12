from pathlib import Path
import re
import shutil
import tempfile

from .common import ROOT, SHA
from .sources import checkout, resolve_refs, xray_lock


def install_linux66_honk_stage(package, tree, profile_id):
    compat = package.get("linux66")
    if not compat or profile_id not in compat.get("profiles", []):
        return
    repository = package["repository"]
    prefix = "https://github.com/"
    slug = repository.removeprefix(prefix).removesuffix(".git")
    release = compat["release"]
    core_commit = compat["core_commit"]
    arch = compat["arch"]
    asset = compat["asset"]
    digest = compat["sha256"]
    arch_suffix = {"x86_64": "X86_64", "aarch64": "AARCH64", "armv7": "ARMV7"}.get(arch)
    if not repository.startswith(prefix) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug):
        raise ValueError("honk: invalid GitHub compatibility repository")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", release):
        raise ValueError("honk: invalid Linux 6.6 release tag")
    if not SHA.fullmatch(core_commit):
        raise ValueError("honk: invalid Linux 6.6 core commit")
    if arch_suffix is None:
        raise ValueError("honk: unsupported Linux 6.6 compatibility architecture")
    if Path(asset).name != asset or not re.fullmatch(r"[A-Za-z0-9._-]+\.tar\.gz", asset):
        raise ValueError("honk: invalid Linux 6.6 core asset")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("honk: invalid Linux 6.6 core SHA256")
    package_dir = tree / "package/honk"
    if not (package_dir / "Makefile").is_file():
        raise ValueError("honk: integrated recipe is missing")
    stage = (
        "# Generated from Config/packages.toml for the Linux 6.6 compatibility lane.\n"
        "PKG_SOURCE_URL:=https://github.com/" + slug + "/releases/download/" + release + "/\n"
        "HONK_CORE_LANE:=linux66\n"
        "CORE_COMMIT:=" + core_commit + "\n"
        "HONK_ASSET_" + arch_suffix + ":=" + asset + "\n"
        "HONK_HASH_" + arch_suffix + ":=" + digest + "\n"
    )
    (package_dir / "generated-stage.mk").write_text(stage)


def replacement_path(tree, index, recipe, outputs, replace):
    """Return None for a new recipe, False to keep upstream, or one feed link."""
    sources = {meta['source'] for binary, meta in index.items() if binary in outputs}
    if not sources:
        if any(Path(meta['source']).parent.name == recipe for meta in index.values()):
            raise ValueError('Occupied recipe with different outputs: ' + recipe)
        return None
    affected = {binary for binary, meta in index.items() if meta['source'] in sources}
    if not affected.intersection(replace):
        return False
    if len(sources) != 1 or affected - replace:
        raise ValueError('Replacement requires all outputs of one recipe: ' + ', '.join(sorted(affected)))
    source = Path(next(iter(sources)))
    path = tree / source.parent
    if (len(source.parts) != 5 or source.parts[:2] != ('package', 'feeds') or source.name != 'Makefile'
            or not path.is_symlink() or path.parent.resolve() != path.parent.absolute()):
        raise ValueError('Cannot safely replace upstream recipe: ' + str(source))
    return path


def recipe_plan(lock, tree, index):
    replace = set(lock['profile'].get('replace', []))
    wanted = {key[8:] for key, value in lock['config'].items()
              if key.startswith('PACKAGE_') and value in ('y', 'm')} | replace
    candidates = []
    for name, package in lock['packages'].items():
        if package['mode'] not in ('whole', 'nested'):
            continue
        for directory in package.get('directories', ['.']):
            recipe = package.get('recipe', name) if directory == '.' else Path(directory).name
            if recipe in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9_+.-]+', recipe):
                raise ValueError('Invalid recipe: ' + recipe)
            outputs = set(package.get('outputs', {}).get(recipe, [recipe]))
            candidates.append((name, directory, recipe, outputs))
    if lock.get('xray_arch'):
        candidates.append(('@xray', '.', 'xray-core', {'xray-core'}))
    plan, claimed, detached = {}, set(), set()
    while candidates:
        pending = []
        for name, directory, recipe, outputs in candidates:
            if not outputs.intersection(wanted):
                pending.append((name, directory, recipe, outputs))
                continue
            link = replacement_path(tree, index, recipe, outputs, replace)
            if link is False:
                missing = (wanted & outputs) - index.keys()
                if missing:
                    raise ValueError('Cannot add partial recipe over upstream outputs: ' + ', '.join(sorted(missing)))
                continue
            if claimed.intersection(outputs) or (link and link in detached):
                raise ValueError('Conflicting recipe candidates: ' + recipe)
            if link:
                detached.add(link)
            claimed.update(outputs)
            plan.setdefault(name, []).append((directory, recipe, link))
            package = lock['packages'].get(name, {})
            wanted.update(package.get('requires', {}).get(recipe, []))
        if len(pending) == len(candidates):
            break
        candidates = pending
    approved = {name for name, meta in index.items() if tree / Path(meta['source']).parent in detached}
    if replace - approved:
        raise ValueError('No matching feed replacement: ' + ', '.join(sorted(replace - approved)))
    added = {recipe for entries in plan.values() for _, recipe, _ in entries}
    for name, package in lock['packages'].items():
        if ((package['mode'] == 'resources' and 'daed' in added) or
                (package['mode'] == 'golang-toolchain' and added.intersection({'dae', 'daed'}))):
            plan[name] = []
    return plan, added


def install_recipes(tree, clone, package, entries):
    parent = tree / ('package/custom' if package['mode'] == 'whole' else 'package')
    for directory, recipe, link in entries:
        origin = clone / directory
        if not origin.resolve().is_relative_to(clone.resolve()) or not (origin / 'Makefile').is_file():
            raise ValueError('Invalid or missing recipe: ' + directory)
        shutil.copytree(origin, parent / recipe, ignore=shutil.ignore_patterns('.git', '.github'))
        if link:
            link.unlink()


def plugin_versions(lock, names, resolved):
    refs = {name: (pkg['repository'], pkg.get('branch'), pkg.get('commit'))
            for name, pkg in lock['packages'].items() if name in names}
    if refs:
        resolved.update(resolve_refs(refs.values(), resolved))
    versions = {'commits': {name: resolved[ref] for name, ref in refs.items()}}
    if '@xray' in names:
        versions['xray'] = xray_lock(lock['xray_arch'])
    return versions


def integrate(lock, tree, index):
    plan, added = recipe_plan(lock, tree, index)
    versions = plugin_versions(lock, plan, {})
    # Install recipes before their supplemental resources and toolchains.
    for name, entries in plan.items():
        if name == '@xray':
            continue
        package = lock['packages'][name]
        mode = package['mode']
        with tempfile.TemporaryDirectory(prefix='owrt-package-') as temporary:
            clone = Path(temporary) / 'source'
            checkout(package['repository'], versions['commits'][name], clone)
            if mode == 'golang-toolchain':
                install_daed_go_toolchain(tree, clone, package['version'])
                use_daed_go_toolchain(tree, package['version'], added)
            elif mode == 'resources':
                package_root = (tree / 'package').resolve()
                for directory in package['directories']:
                    origin = (clone / directory).resolve()
                    target = (tree / 'package' / directory).resolve()
                    if (not origin.is_relative_to(clone.resolve()) or not origin.is_dir()
                            or not target.is_relative_to(package_root) or target == package_root):
                        raise ValueError('Invalid resource directory: ' + directory)
                    shutil.copytree(origin, target, ignore=shutil.ignore_patterns('.git', '.github'))
            else:
                install_recipes(tree, clone, package, entries)
                staged = {recipe for _, recipe, _ in entries}
                if 'honk' in staged:
                    install_linux66_honk_stage(package, tree, lock['profile_id'])
                if 'luci-app-adguardhome-tk' in staged:
                    use_packaged_adguardhome(tree)
                if 'luci-app-daede' in staged:
                    use_feed_daed_defaults(tree)
    if '@xray' in plan:
        xray = versions['xray']
        target = tree / "package/xray-core"
        target.mkdir()
        template = (ROOT / "Scripts/Makefiles/xray-core-prebuilt.mk").read_text()
        replacements = dict(XRAY_VERSION=xray["version"], XRAY_TAG=xray["tag"], XRAY_ASSET=xray["asset"],
                            XRAY_SOURCE=xray["asset"].removesuffix(".zip") + "-" + xray["version"] + "-" + str(xray["asset_id"]) + ".zip",
                            XRAY_HASH=xray["sha256"], XRAY_ARCH_DEPENDS="@" + lock["xray_arch"],
                            XRAY_ARCH_LABEL="x86-64" if lock["xray_arch"] == "x86_64" else "ARM64")
        for key, value in replacements.items():
            template = template.replace("@" + key + "@", value)
        (target / "Makefile").write_text(template)
        link = plan['@xray'][0][2]
        if link:
            link.unlink()
    # Maintain the old Rust build fix without unrelated theme/download hacks.
    if "rust-host" in lock["source"].get("adaptations", []):
        for path in (tree / "feeds/packages").glob("*/rust/Makefile"):
            path.write_text(path.read_text().replace("ci-llvm=true", "ci-llvm=false"))
    return versions, added


def install_daed_go_toolchain(tree, clone, version):
    if not re.fullmatch(r"1\.[0-9]+", version):
        raise ValueError("Invalid dae/daed Go version")
    source = clone / "lang/golang"
    for relative in ("golang-package.mk", "golang-values.mk", "golang-compiler.mk", "golang-version.mk",
                     "golang-bootstrap/Makefile", "golang" + version + "/Makefile"):
        if not (source / relative).is_file():
            raise ValueError("Versioned Go toolchain changed upstream: " + relative)
    # Versioned host binaries coexist with the feed's go-cross compiler. Do not
    # import the default 'golang' alias or replace the upstream feed/helpers.
    shutil.copytree(source, tree / "package/golang-daed", ignore=shutil.ignore_patterns("golang"))


def use_daed_go_toolchain(tree, version, added):
    for name in sorted(added.intersection({"dae", "daed"})):
        path = tree / "package" / name / "Makefile"
        content, dependencies = re.subn(r"(?m)^(PKG_BUILD_DEPENDS[ \t]*:?=[ \t]*)golang/host(?=[ \t]|$)",
                                        lambda m: m[1] + "golang" + version + "/host", path.read_text())
        content, includes = re.subn(r"(?m)^include \$\(TOPDIR\)/feeds/packages/lang/golang/golang-package\.mk[ \t]*$",
                                   "include $(TOPDIR)/package/golang-daed/golang-package.mk", content)
        if dependencies != 1 or includes != 1:
            raise ValueError(name + ": Go build declarations changed upstream")
        path.write_text(content)


def use_feed_daed_defaults(tree):
    """Point the daede LuCI recipe at the upstream feed defaults."""
    path = tree / "package/luci-app-daede/Makefile"
    if not path.is_file():
        raise ValueError("luci-app-daede recipe is missing")
    content = path.read_text()
    replacements = (
        ("$(CURDIR)/../dae/files/dae.config", "$(TOPDIR)/feeds/packages/net/dae/files/dae.config"),
        ("$(CURDIR)/../daed/files/daed.config", "$(TOPDIR)/feeds/packages/net/daed/files/daed.config"),
    )
    for old, new in replacements:
        if old not in content:
            raise ValueError("luci-app-daede backend defaults path changed upstream")
        content = content.replace(old, new)
    path.write_text(content)


def use_packaged_adguardhome(tree):
    # Use the packaged core without changing its version, Go or service files.
    path = tree / "package/custom/luci-app-adguardhome-tk/root/etc/config/AdGuardHome"
    content, count = re.subn(r"(?m)^([ \t]*option[ \t]+binpath[ \t]+)'[^'\n]*'[ \t]*$",
                            lambda m: m[1] + "'/usr/bin/AdGuardHome'", path.read_text())
    if count != 1:
        raise ValueError("AdGuard Home binary path defaults changed upstream")
    path.write_text(content)
