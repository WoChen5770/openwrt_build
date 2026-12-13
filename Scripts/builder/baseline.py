"""Capture the upstream selection before introducing any project recipes."""
from pathlib import Path
import re
import tempfile

from .sources import checkout
from .common import ROOT, read_json, run, write_json
from .config import merge_config, serialize_config, validate_config


def package_index(tree):
    # Kconfig also has PACKAGE_* flags such as *_INCLUDE_Xray. Only real
    # packages from the upstream scanner belong in the image comparison.
    index = {}
    source = None
    current = None
    for line in (tree / 'tmp/.packageinfo').read_text(errors='replace').splitlines():
        key, _, value = line.partition(': ')
        if key == 'Source-Makefile':
            current = None
            source = value.strip()
            if not source.startswith('package/') or '..' in Path(source).parts:
                raise ValueError('Invalid recipe source: ' + source)
        elif key == 'Package':
            current = value.strip()
            if not source or not current:
                raise ValueError('Invalid upstream package metadata')
            if current in index and index[current]['source'] != source:
                raise ValueError('Duplicate recipe for ' + current + ': ' + source + ' vs ' + index[current]['source'])
            index[current] = dict(source=source, abi='', build_only=False, provides=[])
        elif current and key == 'Provides':
            index[current]['provides'] = re.findall(r'(?:^|[ ,]+)([a-zA-Z0-9_.+-]+)', re.sub(r'\([^)]*\)', '', value))
        elif current and key == 'ABI-Version':
            index[current]['abi'] = value.strip()
        elif current and key == 'Build-Only':
            index[current]['build_only'] = value.strip().lower() not in ('', '0', 'false', 'no')
    if not index:
        raise ValueError('No upstream package metadata')
    return index


def selection(values, index):
    return {name: values['PACKAGE_' + name] for name in index
            if values.get('PACKAGE_' + name) in ('y', 'm')}


def read_seed(root, filename):
    source = (root / filename).resolve()
    if not source.is_relative_to(root.resolve()):
        raise ValueError('Upstream config outside source tree')
    return merge_config([source.read_text()])


def native_seed(lock, tree):
    platform = lock['platform']
    target = 'TARGET_' + platform['target']
    selectors = {target: 'y', target + '_' + platform['subtarget']: 'y', platform['device_key']: 'y',
                 'TARGET_MULTI_PROFILE': 'y', 'TARGET_ALL_PROFILES': 'n', 'TARGET_PER_DEVICE_ROOTFS': 'n'}
    path = lock['profile'].get('upstream_config')
    values = {}
    if path is not None or lock['profile'].get('baseline_repository'):
        if not path:
            raise ValueError('Missing upstream_config path')
        if lock['profile'].get('baseline_repository'):
            with tempfile.TemporaryDirectory(prefix='owrt-baseline-') as tmp:
                root = Path(tmp) / 'config-source'
                checkout(lock['profile']['baseline_repository'], lock['baseline_commit'], root)
                values = read_seed(root, path)
        else:
            values = read_seed(tree, path)
        if not values or not any(key.startswith('PACKAGE_') for key in values):
            raise ValueError('Invalid upstream configuration: ' + path)
        single = platform['device_key'].replace('TARGET_DEVICE_', 'TARGET_', 1)
        for key, state in values.items():
            if state == 'y' and key.startswith('TARGET_') and '_DEVICE_' in key and key not in (
                    single, platform['device_key'], 'TARGET_PER_DEVICE_ROOTFS'):
                raise ValueError('Upstream config selects another device: ' + key)
        if values.get('TARGET_ALL_PROFILES') == 'y' or any(values.get(k) == 'n' for k in (
                target, target + '_' + platform['subtarget'])):
            raise ValueError('Upstream configuration conflicts with selected platform')
        if values.pop(single, None) == 'y':
            values.pop('TARGET_PROFILE', None)  # regenerated for multi-profile mode
        if values.get('TARGET_PER_DEVICE_ROOTFS') == 'y':
            raise ValueError('Use a single-device baseline without per-device rootfs overrides')
    return {**values, **selectors}


def expand(tree, values):
    config = tree / '.config'
    config.write_text(serialize_config(values))
    run('make', 'defconfig', cwd=tree)
    return config.read_text()


def check_baseline(tree, profile, seed, values, packages, index, configured):
    # Only target-generated DEFAULT symbols describe board packages. Never
    # infer the expected list from the scanner itself: a feed may be missing.
    declarations = (tree / 'tmp/.config-target.in').read_text()
    defaults = set(re.findall(r'(?m)^\s*config\s+DEFAULT_([A-Za-z0-9_.+-]+)\s*$', declarations))
    if not defaults:
        raise ValueError('Cannot identify board package defaults in tmp/.config-target.in')
    ignored = set(profile.get('baseline_ignore', []))
    required = {'base-files', *profile.get('baseline_required', [])}
    expected = {name for name in defaults if name not in ignored and values.get('DEFAULT_' + name) == 'y'
                and seed.get('PACKAGE_' + name) not in ('n', 'm')}
    required.difference_update(ignored)
    providers = {}
    for name, meta in index.items():
        for alias in meta['provides']:
            providers.setdefault(alias, set()).add(name)
    missing, disabled = [], []
    # Vendor DEFAULT packages may only become selectable after the profile adds
    # its board configuration. baseline_required packages must come from upstream.
    for name in sorted(expected | required):
        choices = {name}
        if name not in required:
            choices.update(providers.get(name, ()))
        if not choices.intersection(index):
            missing.append(name)
        elif not any(
                packages.get(pkg) == 'y'
                or (name not in required and configured.get('PACKAGE_' + pkg) == 'y')
                for pkg in choices):
            disabled.append(name)
    if missing or disabled:
        raise ValueError(f'Incomplete upstream baseline: missing recipes={missing}, not selected={disabled}')


def capture(lock, tree):
    seed = native_seed(lock, tree)
    content = expand(tree, seed)
    validate_config(lock['profile_id'], lock['profile'], content, seed)
    index = package_index(tree)
    values = merge_config([content])
    packages = selection(values, index)
    check_baseline(tree, lock['profile'], seed, values, packages, index, lock['config'])
    (tree / '.upstream.config').write_text(content)
    (ROOT / 'logs').mkdir(exist_ok=True)
    (ROOT / 'logs/upstream.config').write_text(content)
    write_json(tree / '.upstream.json', dict(fingerprint=lock['fingerprint'], packages=packages,
                                            sources={k: v['source'] for k, v in index.items()}))
    print(f'Upstream: {len(packages)} selected packages')
    return values, index


def delta(lock, upstream):
    result = lock['config'].copy()
    # Xray-only is a preset for a newly added PassWall, not an instruction to
    # disable an upstream installation's backends.
    if (upstream.get('PACKAGE_luci-app-passwall') in ('y', 'm')
            and 'luci-app-passwall' not in lock['profile'].get('replace', [])):
        for key in list(result):
            if key.startswith('PACKAGE_luci-app-passwall_INCLUDE_') and key not in lock['requested_packages']:
                del result[key]
    if upstream.get('PACKAGE_easytier') in ('y', 'm') and 'EASYTIER_INCLUDE_WEBCONSOLE' not in lock['requested_packages']:
        result.pop('EASYTIER_INCLUDE_WEBCONSOLE', None)
    return result


def manifest_names(path):
    return parse_manifest(Path(path).read_text())


def parse_manifest(text):
    names = {line.split()[0] for line in text.splitlines()
             if re.match(r'^[a-zA-Z0-9_.+-]+\s+-\s+\S+', line)}
    if not names:
        raise ValueError('Empty or unrecognized manifest')
    return names


def manifest_contains(installed, name, abi=''):
    return name in installed or bool(abi and (name + abi in installed or name + '-' + abi in installed))


def audit(lock, tree, content, manifest=None):
    record = read_json(tree / '.upstream.json')
    if record['fingerprint'] != lock['fingerprint']:
        raise ValueError('Upstream baseline belongs to another build')
    before = record['packages']
    index = package_index(tree)
    after = selection(merge_config([content]), index)
    profile = lock['profile']
    allowed = set(profile.get('remove', []))
    protected = set(profile.get('protect', []))
    ignored = set(profile.get('baseline_ignore', []))
    lost = {k for k, v in before.items() if k not in after or (v == 'y' and after[k] != 'y')}
    replaced = {k for k, src in record['sources'].items() if k in index and index[k]['source'] != src}
    authorized = set(profile.get('replace', []))
    disappeared = record['sources'].keys() - index.keys()
    abis = {name: meta['abi'] for name, meta in index.items() if meta['abi'] and name in after}
    missing = {k for k in protected if after.get(k) != 'y'}
    report = dict(abis=abis, disappeared=sorted(disappeared), unapplied=sorted(authorized - replaced),
                  upstream=before, final=after, added=sorted(after.keys() - before.keys()),
                  removed=sorted(lost), replaced=sorted(replaced), protected=sorted(protected))
    if manifest:
        installed = manifest_names(manifest)
        # OpenWrt appends ABI versions to library names (libfoo1, libfoo2-1).
        for name, state in after.items():
            if name in ignored or state != 'y' or (index[name]['build_only'] and name not in protected):
                continue
            if not manifest_contains(installed, name, abis.get(name)):
                missing.add(name)
        report['installed'] = sorted(installed)
    report['missing'] = sorted(missing)
    write_json(tree / '.package-audit.json', report)
    write_json(ROOT / 'logs/package-audit.json', report)
    problems = {'unexpected removal/downgrade': lost - allowed,
                'unexpected replacement': replaced - authorized,
                'replacement not applied': authorized - replaced,
                'lost recipe outputs': disappeared,
                'missing protected or installed packages': missing}
    errors = [title + ': ' + ', '.join(sorted(names)) for title, names in problems.items() if names]
    if errors:
        raise ValueError('\n'.join(errors))
    print(f'Packages: {len(before)} upstream, {len(after)} final, {len(lost)} removed/downgraded')
    return report
