import ipaddress
import json
import re
import shlex
import shutil

from .common import ROOT


def shell_quote(value):
    if not isinstance(value, str) or any(character in value for character in "\r\n\0"):
        raise ValueError("Firmware defaults must be single-line strings")
    return shlex.quote(value)


def uci_batch_quote(value):
    # The shell expands here-documents even inside UCI's quote characters.
    # Escape for that outer layer after quoting the value for UCI's parser.
    return shell_quote(value).replace("\\", "\\\\").replace("$", "\\$").replace("`", "\\`")


UCODE_TOKEN = re.compile(
    r"""(?P<comment>//[^\n]*|/\*.*?\*/)|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
    r"""|\x60(?:\\.|[^\x60\\])*\x60|[\w$]+|\S""",
    re.S,
)


def ucode_properties(content, start):
    """Yield top-level property names and value spans, leaving comments at the edges."""
    tokens, nesting = [], []
    pairs = {"(": ")", "[": "]", "{": "}"}
    for token in UCODE_TOKEN.finditer(content, start):
        if token.lastgroup == "comment":
            continue
        value = token[0]
        if not nesting and value in (",", "}"):
            if len(tokens) >= 3 and tokens[1][0] == ":":
                yield tokens[0][0].strip("'\""), tokens[2].start(), tokens[-1].end()
            if value == "}":
                return
            tokens.clear()
            continue
        if value in pairs:
            nesting.append(pairs[value])
        elif value in pairs.values() and (not nesting or nesting.pop() != value):
            break
        tokens.append(token)
    raise ValueError("mac80211 wifi-iface section changed upstream")


def rewrite_mac80211_defaults(content, values):
    """Patch OpenWrt's generated Wi-Fi defaults while retaining fail-closed checks."""
    defaults = dict(ssid=values["wifi_ssid"], key=values["wifi_password"],
                    encryption=values["wifi_encryption"], disabled=str(int(values["wifi_disabled"])))
    blocks = list(re.finditer(r"""set_section\(\s*iface\s*,\s*(['"])wifi-iface\1\s*,\s*\{""", content))
    if blocks:
        if len(blocks) != 1:
            raise ValueError("mac80211 wifi-iface section changed upstream")
        fields = {}
        for key, start, end in ucode_properties(content, blocks[0].end()):
            if key not in defaults:
                continue
            if key in fields:
                raise ValueError("mac80211 " + key + " defaults changed upstream")
            fields[key] = (start, end)
        if missing := defaults.keys() - fields.keys():
            raise ValueError("mac80211 " + ", ".join(sorted(missing)) + " defaults changed upstream")
        for key, (start, end) in reversed(fields.items()):
            content = content[:start] + json.dumps(defaults[key]) + content[end:]
    else:
        for key, value in defaults.items():
            pattern = r"^(set \$\{si\}\." + key + r"=).*$"
            quoted = uci_batch_quote(value)
            content, count = re.subn(pattern, lambda match: match[1] + quoted, content, flags=re.M)
            if count != 1:
                raise ValueError("mac80211 " + key + " defaults changed upstream")
    width_5g = int(values.get("wifi_5g_width", 80))
    if width_5g not in (80, 160):
        raise ValueError("wifi_5g_width must be 80 or 160")
    # Upstream indents with tabs; tolerate any whitespace so a re-indent cannot
    # silently disable the 5G width cap.
    width_pattern = re.compile(r"(?m)^([ \t]*)else if \(width > 80\)\n[ \t]*width = 80;")
    width_match = width_pattern.search(content)
    if not width_match or len(width_pattern.findall(content)) != 1:
        raise ValueError("mac80211 channel width defaults changed upstream")
    indent = width_match[1]
    body_indent = re.match(r"[ \t]*", width_match[0].split("\n", 1)[1])[0]
    width_override = (
        indent + 'else if (band_name == "5G" && width > ' + str(width_5g) + ")\n"
        + body_indent + "width = " + str(width_5g) + ";\n"
        + width_match[0].replace("width > 80", 'band_name != "5G" && width > 80', 1)
    )
    content = content[:width_match.start()] + width_override + content[width_match.end():]
    country = str(values.get("wifi_country", "CN")).upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError("wifi_country must be a two-letter country code")
    # Accept both `country || 'US'` and the newer `uc(configured_country || 'US')`.
    # ZWRT uses a double-quoted fallback, while VIKINGYFY uses single quotes.
    # The fallback variable is `country` in old wifi-scripts and
    # `configured_country` in current ones; accept any identifier ending in it.
    country_pattern = re.compile(
        r"\b(?P<variable>\w*country)\s*\|\|\s*(?P<quote>['\"])(?P<fallback>[A-Z0-9]{2})(?P=quote)"
    )
    if len(country_pattern.findall(content)) != 1:
        raise ValueError("mac80211 country fallback changed upstream")
    content = country_pattern.sub(
        lambda match: match["variable"] + " || " + match["quote"] + country + match["quote"],
        content,
    )
    return content


def apply_defaults(tree, values, vendor=False, wireless_defaults=None, wireless=True, project_overlay=True, added=()):
    generator = tree / "package/base-files/files/bin/config_generate"
    content = generator.read_text()
    # Mark only newly generated networks. A late defaults hook must run after
    # vendor network hooks, but must never reset a kept-config sysupgrade.
    anchor = "if [ ! -s /etc/config/network ]; then\n"
    if content.count(anchor) != 1:
        raise ValueError("Fresh network generation guard changed upstream")
    content = content.replace(anchor, anchor + "\ttouch /etc/.project-lan-defaults-pending /etc/.project-system-defaults-pending || exit 1\n")
    if '999-project-ipv6' in values['uci_scripts']:
        content = content.replace(anchor, anchor + "\ttouch /etc/.project-ipv6-defaults-pending || exit 1\n")
    generator.write_text(content)
    if wireless and vendor and wireless_defaults == "mtwifi-shell":
        path = tree / "package/mtk/applications/mtwifi-cfg/files/mtwifi.sh"
        content = path.read_text()
        for key, value in (("ssid", uci_batch_quote(values["wifi_ssid"])),
                           ("encryption", uci_batch_quote(values["wifi_encryption"]))):
            pattern = r"(?m)^([ \t]*set wireless\.default_\$\{dev\}\." + key + r"=).*$"
            replacement = lambda m: m[1] + value
            if key == "encryption":
                def replacement(match):
                    indent = re.match(r"[ \t]*", match[1])[0]
                    return (match[1] + value + "\n" + indent + "set wireless.default_${dev}.key=" +
                            uci_batch_quote(values["wifi_password"]) + "\n" + indent +
                            "set wireless.default_${dev}.disabled=" + str(int(values["wifi_disabled"])))
            content, count = re.subn(pattern, replacement, content)
            if count != 1:
                raise ValueError("Vendor shell Wi-Fi " + key + " defaults changed upstream")
        path.write_text(content)
    elif wireless and vendor:
        path = tree / "package/mtk/applications/mtwifi-cfg-ucode/files/lib/wifi/mtwifi.uc"
        content = path.read_text()
        for anchor, value in ((r'"ssid": defs\.ssid,', '"ssid": ' + json.dumps(values["wifi_ssid"]) + ','),
                              (r'"encryption": "none"', '"encryption": ' + json.dumps(values["wifi_encryption"]) +
                               ',\n        "key": ' + json.dumps(values["wifi_password"]) +
                               ',\n        "disabled": "' + str(int(values["wifi_disabled"])) + '"')):
            content, count = re.subn(anchor, lambda _: value, content)
            if count != 1:
                raise ValueError("Vendor Wi-Fi defaults changed upstream")
        path.write_text(content)
    elif wireless:
        path = tree / "package/network/config/wifi-scripts/files/lib/wifi/mac80211.uc"
        path.write_text(rewrite_mac80211_defaults(path.read_text(), values))
    overlay = tree / "files/etc/uci-defaults"
    if project_overlay:
        overlay.mkdir(parents=True, exist_ok=True)
        for name in ('95-project-defaults', '999-project-lan', '999-project-theme', *values['uci_scripts']):
            if not re.fullmatch(r'[A-Za-z0-9_-]+', name) or (overlay / name).exists() or (overlay / name).is_symlink():
                raise ValueError('Invalid or occupied UCI defaults path: ' + name)
        for name in values['uci_scripts']:
            original = ROOT / 'Scripts/uci-defaults' / name
            destination = overlay / original.name
            shutil.copy2(original, destination)
            destination.chmod(0o755)
    if values.get("network_tuning"):
        # Boot sysctl applies fq before netifd creates interfaces, not in uci-defaults.
        sysctl = tree / "files/etc/sysctl.d"
        sysctl.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "Scripts/Files/network-tuning.conf", sysctl / "11-project-network.conf")
    if project_overlay:
        # Only system settings; never overwrite restored wireless/network configuration.
        script = "#!/bin/sh\n[ -f /etc/.project-system-defaults-pending ] || exit 0\n"
        for option in ('hostname', 'timezone', 'zonename'):
            script += f"uci set system.@system[0].{option}=" + shell_quote(values[option]) + " || exit 1\n"
        script += "uci commit system || exit 1\n"
        if values.get('theme'):
            script += "uci set luci.main.mediaurlbase=" + shell_quote("/luci-static/" + values["theme"]) + " || exit 1\n"
            script += "uci commit luci || exit 1\n"
            # Keep a late marker so upstream board-level 99-* theme migration
            # cannot replace the project theme after this script runs.
            script += "touch /etc/.project-theme-defaults-pending || exit 1\n"
        script += "rm -f /etc/.project-system-defaults-pending || exit 1\n"
        (overlay / "95-project-defaults").write_text(script)
        (overlay / '95-project-defaults').chmod(0o755)
        if values.get('theme'):
            late_theme = overlay / '999-project-theme'
            late_theme.write_text(
                "#!/bin/sh\n"
                "[ -f /etc/.project-theme-defaults-pending ] || exit 0\n"
                "uci set luci.main.mediaurlbase=" + shell_quote("/luci-static/" + values["theme"]) + " || exit 1\n"
                "uci commit luci || exit 1\n"
                "rm -f /etc/.project-theme-defaults-pending || exit 1\n"
                "exit 0\n"
            )
            late_theme.chmod(0o755)
        lan_address = str(ipaddress.IPv4Address(values['lan_ip'])) + '/24'
        lan = overlay / '999-project-lan'
        lan.write_text('#!/bin/sh\n[ -f /etc/.project-lan-defaults-pending ] || exit 0\n'
                       '[ "$(uci -q get network.lan.proto)" = static ] || exit 1\n'
                       'uci set network.lan.ipaddr=' + shell_quote(lan_address) + ' || exit 1\n'
                       'uci commit network || exit 1\nrm -f /etc/.project-lan-defaults-pending || exit 1\n')
        lan.chmod(0o755)
    password = values.get("root_password_hash")
    if password:
        if not isinstance(password, str) or any(c in password for c in ":\r\n\0") or any(c.isspace() for c in password):
            raise ValueError("Invalid root password hash")
        path = tree / "package/base-files/files/etc/shadow"
        content, count = re.subn(r"^root:[^:]*:", lambda _: "root:" + password + ":", path.read_text(), flags=re.M)
        if count != 1:
            raise ValueError("Cannot set root password hash")
        path.write_text(content)
    if vendor:
        # Set packaged defaults, not restored UCI state. The init scripts respect
        # these switches, so a kept-config sysupgrade must not disable services.
        for relative, options in (
            ("package/daed/files/daed.config", ("enabled",)),
            ("package/honk/files/honk.config", ("enabled",)),
        ):
            path = tree / relative
            if relative.split("/")[1] not in added or not path.is_file():
                continue
            content = path.read_text()
            for option in options:
                pattern = r"(?m)^([ \t]*option[ \t]+" + option + r"[ \t]+)(?:'[^'\n]*'|\"[^\"\n]*\"|\S+)[ \t]*$"
                content, count = re.subn(pattern, lambda m: m[1] + "'0'", content)
                if count != 1:
                    raise ValueError("Service defaults changed upstream: " + relative + " / " + option)
            path.write_text(content)


def customize_luci(tree, values, identity):
    root = tree / "feeds/luci"
    status_files = list((root / "modules/luci-mod-status").rglob("10_system.js"))
    flash_files = list((root / "modules/luci-mod-system").rglob("flash.js"))
    if not status_files or not flash_files:
        raise ValueError("LuCI status/upgrade modules are missing")
    stamp = identity["repository_owner"] + "-" + identity["build_date"]
    for path in status_files:
        legacy = "(luciversion || '')"
        joined = "[firmware, luciversion.branch].filter(Boolean).join(' / ')"
        content = path.read_text()
        if content.count(legacy) == 1 and content.count(joined) == 0:
            replacement = legacy + " + " + json.dumps(" / " + stamp)
        elif content.count(joined) == 1 and content.count(legacy) == 0:
            replacement = (
                "[firmware, luciversion.branch, " + json.dumps(stamp)
                + "].filter(Boolean).join(' / ')"
            )
        else:
            raise ValueError("LuCI firmware version anchor changed upstream")
        path.write_text(content.replace(legacy if legacy in content else joined, replacement))
    lan_ip = str(ipaddress.IPv4Address(values["lan_ip"]))
    for path in flash_files:
        content, count = re.subn(r"(['\"])192\.168\.\d+\.\d+\1",
                                lambda m: m[1] + lan_ip + m[1], path.read_text())
        if not count:
            raise ValueError("LuCI default reconnect IP changed upstream")
        path.write_text(content)
