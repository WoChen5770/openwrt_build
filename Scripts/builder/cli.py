"""Plan and verify upstream-first ImmortalWrt builds."""
import argparse
import subprocess

from .artifacts import collect
from .cache import cache_plan, cache_refresh
from .common import ROOT, read_lock, read_toml
from .fingerprints import ci_hash
from .config import compression_profile, config_for, profile_platform
from .pipeline import prepare
from .planner import plan
from .sources import checkout_locked


def check(args):
    specs = read_toml(ROOT / 'Config/profiles.toml')
    packages = read_toml(ROOT / 'Config/packages.toml')
    defaults = read_toml(ROOT / 'Config/firmware-defaults.toml')
    read_toml(ROOT / 'Config/build-settings.toml')
    features = {p.stem for p in (ROOT / 'Config/features').glob('*.config')}
    for script in defaults.get('uci_scripts', []):
        if not (ROOT / 'Scripts/uci-defaults' / script).is_file():
            raise ValueError('Missing uci-defaults script: ' + script)
    for feature, fdefaults in defaults.get('feature_defaults', {}).items():
        if feature not in features:
            raise ValueError('Unknown feature in firmware-defaults.toml: ' + feature)
        for script in fdefaults.get('uci_scripts', []):
            if not (ROOT / 'Scripts/uci-defaults' / script).is_file():
                raise ValueError('Missing uci-defaults script: ' + script)
    for name, package in packages.items():
        unknown = set(package.get('profiles', [])) - specs['profiles'].keys() - {'all'}
        feature = package.get('feature')
        if feature is not None and feature not in features:
            raise ValueError('Unknown plugin feature: ' + name)
        if not package.get('profiles') and not feature:
            raise ValueError('Missing plugin selector: ' + name)
        if unknown or package['mode'] not in ('whole', 'nested', 'resources', 'golang-toolchain'):
            raise ValueError('Invalid plugin configuration: ' + name)
        linux66_unknown = set(package.get('linux66', {}).get('profiles', [])) - specs['profiles'].keys()
        if linux66_unknown:
            raise ValueError('Invalid linux66 profile in plugin: ' + name)
    for name, profile in specs['profiles'].items():
        source = specs['sources'][profile['source']]
        config = config_for(profile)
        patches = list(profile.get('patches', [])) + list(compression_profile(name, profile).get('patches', []))
        patches.extend(p for p in profile.get('compression_patches', {}).values() if p)
        for patch in dict.fromkeys(patches):
            if not (ROOT / patch).is_file():
                raise ValueError('Missing patch: ' + patch)
        print(name, source['branch'], profile_platform(profile)['device'], len(config), 'settings')


def local(args):
    """Run the CI stages locally in a fresh Linux workspace; never publish."""
    lock = read_lock(args.lock)
    if lock['ci_hash'] != ci_hash():
        raise ValueError('The lock requires a matching repository checkout')
    args.commit = lock['source']['commit']
    args.fingerprint = lock['fingerprint']
    checkout_locked(args)
    prepare(args)
    if args.command == 'build':
        subprocess.run(['bash', ROOT / 'Scripts/compile.sh', args.source, ROOT / 'logs'], check=True)
        collect(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    p = sub.add_parser("plan")
    p.add_argument("--profile", default="all")
    p.add_argument("--commit")
    p.add_argument("--packages", default="")
    p.add_argument("--kernel-compression", choices=("profile", "lzma", "gzip"), default="profile")
    p.add_argument("--event", default="workflow_dispatch")
    p.add_argument("--force", action="store_true")
    p.add_argument("--output-dir", default=".state")
    p.add_argument("--github-output")
    for name in ("prepare", "collect", "validate", "build"):
        p = sub.add_parser(name)
        p.add_argument("--source", required=True)
        p.add_argument("--lock", required=True)
        if name in ("collect", "build"):
            p.add_argument("--output-dir", default="out")
    p = sub.add_parser("cache-plan")
    p.add_argument("--source", required=True)
    p.add_argument("--lock", required=True)
    p.add_argument("--github-output", required=True)
    p = sub.add_parser("cache-refresh")
    p.add_argument("--source", required=True)
    p = sub.add_parser("checkout")
    p.add_argument("--source", required=True)
    p.add_argument("--lock", required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--fingerprint", required=True)
    args = parser.parse_args()
    {"validate": local, "build": local, "check": check, "plan": plan, "checkout": checkout_locked, "prepare": prepare, "collect": collect,
     "cache-plan": cache_plan, "cache-refresh": cache_refresh}[args.command](args)


if __name__ == "__main__":
    main()
