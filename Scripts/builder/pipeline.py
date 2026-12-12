from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

from .baseline import audit, capture, delta, expand
from .common import ROOT, fingerprint, read_lock, run, write_json
from .config import validate_config
from .defaults import apply_defaults, customize_luci
from .fingerprints import ci_hash
from .patches import apply_kernel_config, apply_source_patches, apply_ustream_ssl_write_patch
from .plugins import integrate


def build_identity(lock):
    started = datetime.now(timezone.utc)
    return dict(repository_owner=lock["repository_owner"],
                built_at=started.isoformat(timespec="seconds").replace("+00:00", "Z"),
                build_date=started.astimezone(timezone(timedelta(hours=8))).strftime("%y.%m.%d-%H.%M.%S"),
                profile_id=lock["profile_id"], fingerprint=lock["fingerprint"],
                source_commit=lock["source"]["commit"], ci_commit=os.environ.get("GITHUB_SHA", "local"),
                run_id=os.environ.get("GITHUB_RUN_ID", "local"), run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", "1"))


def prepare(args):
    lock = read_lock(args.lock)
    if lock["ci_hash"] != ci_hash():
        raise ValueError("CI files changed since planning")
    tree = Path(args.source).resolve()
    if run("git", "-C", str(tree), "rev-parse", "HEAD") != lock["source"]["commit"]:
        raise ValueError("Upstream SHA does not match plan")
    if (tree / '.upstream.json').exists():
        raise ValueError('Baseline already captured; prepare requires a fresh checkout')
    (tree / ".build-complete.json").unlink(missing_ok=True)
    (tree / "feeds.conf").write_text("".join(
        f"{feed['kind']} {feed['name']} {feed['repository']}^{feed['commit']}\n"
        for feed in lock["source"]["feeds"]
    ))
    run("./scripts/feeds", "update", "-a", cwd=tree)
    for feed in lock["source"]["feeds"]:
        actual = run("git", "-C", str(tree / "feeds" / feed["name"]), "rev-parse", "HEAD")
        if actual != feed["commit"]:
            raise ValueError("Feed checkout mismatch: " + feed["name"])
    run("./scripts/feeds", "install", "-a", cwd=tree)
    upstream, index = capture(lock, tree)
    versions, added = integrate(lock, tree, index)
    plugins = dict(plan=lock['fingerprint'], versions=versions, recipes=sorted(added))
    write_json(tree / '.plugin-lock.json', plugins)
    write_json(ROOT / 'logs/plugin-lock.json', plugins)
    identity = build_identity(lock)
    identity['plugin_fingerprint'] = fingerprint(plugins)
    private = ROOT / "Scripts/PRIVATE.sh"
    if private.is_file():
        print("Applying trusted Scripts/PRIVATE.sh")
        platform = lock["platform"]
        env = {**os.environ, "GITHUB_WORKSPACE": str(ROOT), "WRT_PROFILE": lock["profile_id"],
               "WRT_TARGET": platform["target"], "WRT_SUBTARGET": platform["subtarget"],
               "WRT_IP": lock["defaults"]["lan_ip"], "WRT_MARK": identity["repository_owner"],
               "WRT_DATE": identity["build_date"], "WRT_BRANCH": lock["source"]["branch"],
               "WRT_INFO": lock["profile"]["source"]}
        env.pop("GH_TOKEN", None)
        env.pop("GITHUB_TOKEN", None)
        run("bash", str(private), cwd=tree, env=env)
    adaptations = lock["source"].get("adaptations", [])
    vendor = lock["source"].get("vendor_wireless", False)
    apply_defaults(tree, lock["defaults"], vendor, lock["source"].get("wireless_defaults"),
                   lock["defaults"].get("wireless", True), project_overlay=True, added=added)
    profile_patches = lock["profile"].get("patches", [])
    apply_source_patches(tree, profile_patches)
    if "ustream-ssl" in adaptations:
        apply_ustream_ssl_write_patch(tree)
    apply_kernel_config(tree, lock["profile"])
    if "luci-version" in adaptations:
        customize_luci(tree, lock["defaults"], identity)
    write_json(tree / ".build-identity.json", identity)
    write_json(tree / "files/usr/share/openwrt-build/build-info.json", identity)
    values = delta(lock, upstream)
    actual = expand(tree, {**upstream, **values})
    audit(lock, tree, actual)
    validate_config(lock["profile_id"], lock["profile"], actual, values)
    print("Configuration verified: " + lock["profile_id"])
