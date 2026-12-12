import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess

from .cache import assign_cache_writers
from .common import FIRMWARE_INPUTS, NETWORK_WORKERS, ROOT, SHA, fingerprint, read_toml, run, write_json
from .config import compression_profile, config_for, defaults, merge_config, package_overrides, profile_platform
from .fingerprints import ci_hash, firmware_fingerprint, firmware_marker, input_hash
from .plugins import plugin_versions
from .sources import parse_feeds, request, resolve_refs


def unchanged_release(lock, body, resolved):
    if firmware_marker(lock['firmware_fingerprint']) not in body:
        return False
    markers = re.findall(r'<!-- plugin-versions:(\{[^\r\n]*\}) -->', body)
    if len(markers) != 1:
        return False
    try:
        previous = json.loads(markers[0])
    except (ValueError, RecursionError):
        return False
    if not isinstance(previous, dict) or not isinstance(previous.get('commits'), dict):
        return False
    commits = previous['commits']
    if (commits.keys() - lock['packages'].keys() or previous.keys() - {'commits', 'xray'}
            or not all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in commits.values())):
        return False
    names = set(commits)
    if 'xray' in previous:
        if not lock.get('xray_arch'):
            return False
        names.add('@xray')
    # Release content supplies names only. Resolve URLs and refs from this checkout.
    try:
        return previous == plugin_versions(lock, names, resolved)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Cannot compare plugins for {lock['profile_id']}; scheduling fresh preparation: {exc}")
        return False


def plan(args):
    code_hash = ci_hash()
    settings = read_toml(ROOT / "Config/build-settings.toml")
    if type(settings["scheduled_builds"]) is not bool:
        raise ValueError("scheduled_builds must be a boolean")
    for key in ("max_parallel", "artifact_retention_days"):
        if type(settings[key]) is not int or settings[key] < 1:
            raise ValueError(key + " must be a positive integer")
    matrix = []
    locks = {}
    output = Path(args.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    specs = read_toml(ROOT / "Config/profiles.toml")
    if args.profile != "all" and args.profile not in specs["profiles"]:
        raise ValueError("Unknown profile")
    if args.commit and args.profile == "all":
        raise ValueError("A commit override requires a single profile")
    if args.commit and not SHA.fullmatch(args.commit):
        raise ValueError("A pinned commit must be a full 40-character SHA")
    compression = getattr(args, "kernel_compression", "profile")
    if compression != "profile" and args.profile == "all":
        raise ValueError("A kernel compression override requires a single profile")
    overrides = package_overrides(getattr(args, "packages", ""))
    owner = os.environ.get("GITHUB_REPOSITORY", "local/local").split("/", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9-]+", owner):
        raise ValueError("Invalid repository owner")
    if args.event != "schedule" or settings["scheduled_builds"]:
        profiles = {name: compression_profile(name, profile, compression)
                    for name, profile in specs["profiles"].items() if args.profile in ("all", name)}
        # A private hook can depend on any project file.
        shared_inputs = code_hash if (ROOT / "Scripts/PRIVATE.sh").is_file() else input_hash(FIRMWARE_INPUTS)
        base_defaults = defaults()
        private = ROOT / "Config/PRIVATE.config"
        private_content = private.read_text() if private.is_file() else ""
        configurations = {name: config_for(profile, overrides, private_content)
                          for name, profile in profiles.items()}
        known = []
        if args.event == "schedule" or not args.force:
            repository = os.environ.get("GITHUB_REPOSITORY")
            if not repository:
                raise ValueError("Release comparison requires GITHUB_REPOSITORY; use --force for a local plan")
            pages = json.loads(run("gh", "api", "repos/" + repository + "/releases?per_page=100", "--paginate", "--slurp"))
            known = [r for page in pages for r in page if not r["draft"] and not r.get("prerelease")]
            known.sort(key=lambda r: (r.get("published_at") or "", r["id"]), reverse=True)
        packages = read_toml(ROOT / "Config/packages.toml")
        selected_packages = {
            name: {key: package for key, package in packages.items()
                   if package.get('feature') in profiles[name].get('features', [])
                   or set(package.get('profiles', [])).intersection({'all', name})}
            for name in profiles}
        source_refs = {profile["source"]: (specs["sources"][profile["source"]]["repository"],
                                          specs["sources"][profile["source"]]["branch"], args.commit)
                       for profile in profiles.values()}
        resolved = resolve_refs(source_refs.values())

        def load_source(source_id):
            source = specs["sources"][source_id]
            commit = resolved[source_refs[source_id]]
            repo = source["repository"].rstrip("/")
            if not repo.startswith("https://github.com/"):
                raise ValueError("Unsupported source repository host: " + source["repository"])
            slug = repo.removeprefix("https://github.com/").removesuffix(".git")
            content = request("https://raw.githubusercontent.com/" + slug + "/" + commit + "/feeds.conf.default").decode()
            return {**source, "commit": commit, "feeds": parse_feeds(content)}

        with concurrent.futures.ThreadPoolExecutor(max_workers=NETWORK_WORKERS) as pool:
            sources = dict(zip(source_refs, pool.map(load_source, source_refs)))
        feed_refs = [(feed["repository"], feed["branch"], feed["commit"])
                     for source in sources.values() for feed in source["feeds"]]
        resolved = resolve_refs(feed_refs, resolved)
        for source in sources.values():
            source["feeds"] = [{**feed, "commit": resolved[(feed["repository"], feed["branch"], feed["commit"])]}
                               for feed in source["feeds"]]
        for profile_id, profile in profiles.items():
            platform = profile_platform(profile)
            source_id = profile["source"]
            lock = dict(profile_id=profile_id, profile=profile, platform=platform,
                        source=sources[source_id], packages=selected_packages[profile_id],
                        ci_hash=code_hash, defaults=defaults(profile_id, specs, base_defaults, configurations[profile_id]),
                        config=configurations[profile_id],
                        repository_owner=owner)
            lock["requested_packages"] = merge_config([private_content, overrides])
            if profile.get('baseline_repository'):
                if not profile.get('upstream_config') or not profile['baseline_repository'].startswith('https://'):
                    raise ValueError('External baseline requires HTTPS repository and upstream_config')
                baseline_commit = profile.get('baseline_commit')
                if baseline_commit and not SHA.fullmatch(baseline_commit):
                    raise ValueError('baseline_commit must be a full 40-character SHA')
                if not baseline_commit and not profile.get('baseline_branch'):
                    raise ValueError('External baseline requires baseline_branch or baseline_commit')
                ref = (profile['baseline_repository'], profile.get('baseline_branch'), baseline_commit)
                resolved = resolve_refs([ref], resolved)
                lock['baseline_commit'] = resolved[ref]
            if lock["config"].get("PACKAGE_xray-core") == "y" and profile.get('prebuilt_xray', False):
                arch = profile.get('prebuilt_arch')
                if not arch and (platform['target'], platform['subtarget']) == ('x86', '64'):
                    arch = 'x86_64'
                if arch not in ('x86_64', 'aarch64'):
                    raise ValueError('Specify a supported prebuilt_arch for ' + profile_id)
                lock['xray_arch'] = arch
            lock["firmware_fingerprint"] = firmware_fingerprint(lock, shared_inputs)
            lock["fingerprint"] = fingerprint(lock)
            releases = [r for r in known if re.fullmatch(re.escape(profile_id) + r'-r\d+-\d+', r['tag_name'])]
            if args.event == 'schedule':
                releases = releases[:1]
            unchanged = any(unchanged_release(lock, r.get('body') or '', resolved) for r in releases)
            if unchanged:
                print("Unchanged: " + profile_id)
                continue
            locks[profile_id] = lock
            variant = profile.get("kernel_compression", "default")
            group = "firmware-" + profile_id + ("-" + variant if variant != "default" else "")
            matrix.append(dict(profile=profile_id, source_commit=lock["source"]["commit"], fingerprint=lock["fingerprint"],
                               kernel_compression=variant, concurrency_group=group))
    assign_cache_writers(matrix, locks)
    if ci_hash() != code_hash:
        raise ValueError("CI files changed while planning; retry with a stable checkout")
    result = dict(matrix=dict(include=matrix), has_builds=bool(matrix), max_parallel=settings["max_parallel"],
                  retention_days=settings["artifact_retention_days"])
    for profile_id, lock in locks.items():
        write_json(output / (profile_id + ".json"), lock)
    write_json(output / "matrix.json", result)
    print(json.dumps(result, ensure_ascii=False))
    if args.github_output:
        with open(args.github_output, "a") as stream:
            for key, value in result.items():
                stream.write(key + "=" + json.dumps(value, separators=(",", ":")) + "\n")
