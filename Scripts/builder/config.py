import re

from .common import ROOT, read_toml


def merge_config(fragments):
    values = {}
    for fragment in fragments:
        for line in fragment.splitlines():
            selected = re.fullmatch(r"CONFIG_([^=]+)=(.+)", line.strip())
            disabled = re.fullmatch(r"# CONFIG_(\S+) is not set", line.strip())
            if selected:
                values[selected[1]] = selected[2]
            elif disabled:
                values[disabled[1]] = "n"
    return values


PROJECT_CONFIG = {
    "TARGET_ALL_PROFILES": "n",
    "TARGET_MULTI_PROFILE": "y",
    "TARGET_PER_DEVICE_ROOTFS": "n",
}


def serialize_config(values):
    return "".join(f"# CONFIG_{key} is not set\n" if value == "n" else f"CONFIG_{key}={value}\n"
                   for key, value in values.items())


def profile_platform(profile, values=None):
    """Read the single target/subtarget/device selection from the profile Config."""
    if values is None:
        values = merge_config([(ROOT / profile["config"]).read_text()])
    devices = []
    for key, value in values.items():
        match = re.fullmatch(r"TARGET_DEVICE_(.+)_DEVICE_(.+)", key)
        if match and value == "y":
            devices.append((match.group(1), match.group(2)))
    if len(devices) != 1:
        raise ValueError(profile["config"] + ": expected exactly one selected device")
    platform, device = devices[0]
    excluded = (
        "TARGET_ALL_PROFILES", "TARGET_MULTI_PROFILE", "TARGET_PER_DEVICE_ROOTFS",
        "TARGET_ROOTFS_", "TARGET_IMAGES_", "TARGET_KERNEL_", "TARGET_INITRAMFS_",
        "TARGET_DEVICE_",
    )
    targets = [key.removeprefix("TARGET_") for key, value in values.items()
               if value == "y" and key.startswith("TARGET_") and not key.startswith(excluded)]
    candidates = [target for target in targets if platform.startswith(target + "_")]
    if not candidates:
        raise ValueError(profile["config"] + ": target and subtarget are not both selected")
    target = min(candidates, key=len)
    subtarget = platform[len(target) + 1:]
    target_key = "TARGET_" + target
    subtarget_key = "TARGET_" + target + "_" + subtarget
    device_key = "TARGET_DEVICE_" + platform + "_DEVICE_" + device
    if not subtarget or values.get(target_key) != "y" or values.get(subtarget_key) != "y":
        raise ValueError(profile["config"] + ": target and subtarget are not both selected")
    return dict(target=target, subtarget=subtarget, device=device, device_key=device_key)


def config_for(profile, packages="", private_content=None):
    selections = [serialize_config(PROJECT_CONFIG)]
    for feature in profile.get('features', []):
        if not re.fullmatch(r'[a-z0-9-]+', feature):
            raise ValueError('Invalid feature: ' + feature)
        selections.append((ROOT / 'Config/features' / (feature + '.config')).read_text())
    selections.append((ROOT / profile['config']).read_text())
    if private_content is None:
        private = ROOT / 'Config/PRIVATE.config'
        private_content = private.read_text() if private.is_file() else ''
    selections.extend([private_content, package_overrides(packages)])
    values = merge_config(selections)
    for action in ('protect', 'remove', 'replace', 'add', 'baseline_required', 'baseline_ignore'):
        names = profile.get(action, [])
        if not isinstance(names, list) or not all(isinstance(n, str) and re.fullmatch(r'[A-Za-z0-9_+.-]+', n) for n in names):
            raise ValueError('Invalid package policy: ' + action)
    if set(profile.get('remove', [])).intersection(profile.get('add', []) + profile.get('replace', [])):
        raise ValueError('Package cannot be both removed and added/replaced')
    if set(profile.get('baseline_required', [])).intersection(profile.get('baseline_ignore', [])):
        raise ValueError('Package cannot be both required and ignored in the baseline')
    for name in profile.get('add', []):
        values['PACKAGE_' + name] = 'y'
    for name in profile.get('remove', []):
        values['PACKAGE_' + name] = 'n'
    for name in profile.get('protect', []):
        if values.get('PACKAGE_' + name, 'y') != 'y':
            raise ValueError('Cannot disable protected package: ' + name)
        values['PACKAGE_' + name] = 'y'
    for key in ('TARGET_MULTI_PROFILE', 'TARGET_ALL_PROFILES', 'TARGET_PER_DEVICE_ROOTFS'):
        if values[key] != PROJECT_CONFIG[key]:
            raise ValueError('Single-device builds require CONFIG_' + key + '=' + PROJECT_CONFIG[key])
    platform = profile_platform(profile)
    if profile_platform(profile, values) != platform:
        raise ValueError(profile["config"] + ": overrides must retain the profile target, subtarget and device")
    return values


def package_overrides(content):
    # Same PACKAGE input as OpenWRT-CI, but only package selections, never shell.
    content = content.replace("\\n", "\n")
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("# CONFIG_") and not re.fullmatch(r"# CONFIG_PACKAGE_[A-Za-z0-9_.+-]+ is not set", line):
            raise ValueError("PACKAGE accepts only package selections")
        if line and not line.startswith("#") and not re.fullmatch(r"CONFIG_PACKAGE_[A-Za-z0-9_.+-]+=[ymn]", line):
            raise ValueError("PACKAGE accepts only CONFIG_PACKAGE_name=y/m/n lines")
    return content


def validate_config(profile_id, profile, content, selections=None):
    values = merge_config([content])
    selections = config_for(profile) if selections is None else selections
    platform = profile_platform(profile)
    errors = []
    requirements = {**selections, "TARGET_" + platform["target"]: "y",
                    "TARGET_" + platform["target"] + "_" + platform["subtarget"]: "y",
                    platform["device_key"]: "y"}
    for key, expected in requirements.items():
        actual = values.get(key)
        if expected in ("y", "m"):
            if actual not in (expected, "y"):
                errors.append("Missing CONFIG_" + key + "=" + expected + "; got " + str(actual or "<missing>"))
        elif expected == "n":
            if actual in ("y", "m"):
                errors.append("Expected CONFIG_" + key + " to remain disabled; got " + actual)
        elif actual != expected:
            errors.append("Expected CONFIG_" + key + "=" + expected + "; got " + str(actual or "<missing>"))
    if any(key.startswith("TARGET_DEVICE_") and value == "y" and key != platform["device_key"]
           for key, value in values.items()):
        errors.append("More than one device selected")
    if values.get("TARGET_ALL_PROFILES") == "y":
        errors.append("All-device builds are not allowed")
    if errors:
        raise ValueError(profile_id + " configuration mismatch:\n" + "\n".join(errors))


def defaults(profile_id=None, specs=None, values=None, selections=None):
    values = dict(read_toml(ROOT / "Config/firmware-defaults.toml") if values is None else values)
    if profile_id is not None:
        specs = read_toml(ROOT / "Config/profiles.toml") if specs is None else specs
        profiles = specs["profiles"]
        profile = profiles[profile_id]
        source = specs["sources"][profile["source"]]
        values["hostname"] = profile["hostname"]
        profile_config = config_for(profile) if selections is None else selections
        overrides = values.pop('feature_defaults', {})
        values['uci_scripts'] = list(values.get('uci_scripts', []))
        for feature in profile.get('features', []):
            options = overrides.get(feature, {})
            values['uci_scripts'].extend(options.get('uci_scripts', []))
            if 'theme' in options:
                values['theme'] = options['theme']
        values["language_zh_cn"] = profile_config.get("LUCI_LANG_zh_Hans") == "y"
        platform = profile_platform(profile)
        values["theme"] = profile.get("theme", values.get("theme", ""))
        if values["theme"] and profile_config.get("PACKAGE_luci-theme-" + values["theme"]) in ("n", "m"):
            raise ValueError("Default theme must be installed in the image")
        values["wireless"] = profile.get("wireless", platform["target"] != "x86")
        if source.get("network_tuning") and platform["target"] != "x86":
            values["network_tuning"] = True
    return values


def compression_profile(profile_id, profile, compression="profile"):
    if compression not in ("profile", "lzma", "gzip"):
        raise ValueError("Invalid kernel compression")
    choices = profile.get('compression_patches', {})
    if not choices and compression == 'profile':
        return dict(profile)
    selected = profile.get('kernel_compression') if compression == 'profile' else compression
    if selected not in choices or selected not in ('lzma', 'gzip'):
        raise ValueError(profile_id + ': unsupported kernel compression')
    patches = list(profile.get('patches', []))
    if choices[selected]:
        patches.insert(0, choices[selected])
    return {**profile, 'kernel_compression': selected, 'patches': patches}
