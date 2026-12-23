"""Resolve pCloud versions using package-style version constraints."""
import re

VERSION = re.compile(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")
TOKEN = re.compile(r"(\^|~|>=|<=|>|<|=)?\s*(v?\d+(?:\.(?:\d+|[xX*])){0,2}|\*)")
PREVIEW = re.compile(r"v(\d+)\.(\d+)\.(\d+)-preview-(\d+)")


def matches_version(version, requested):
    """Match exact versions, prefixes, wildcards, comparisons, caret and tilde."""
    requested = requested.strip()
    if requested == "latest":
        return True
    requested = re.sub(r"^latest\s+", "", requested.strip())
    tokens = []
    pos = 0
    while pos < len(requested):
        match = TOKEN.match(requested, pos)
        if not match:
            raise ValueError("Invalid version constraint: " + requested)
        tokens.append(match.groups())
        pos = match.end()
        if pos < len(requested):
            separator = re.match(r"[\s,]+", requested[pos:])
            if not separator:
                raise ValueError("Invalid version constraint: " + requested)
            pos += separator.end()
    if not tokens:
        raise ValueError("Empty version constraint")
    for operator, value in tokens:
        if value == "*":
            if operator not in (None, "="):
                raise ValueError("Invalid wildcard constraint")
            continue
        parts = value.lstrip("v").split(".")
        numeric = []
        wildcard = False
        for part in parts:
            if part.lower() in ("x", "*"):
                wildcard = True
            elif wildcard:
                raise ValueError("Invalid wildcard constraint")
            else:
                numeric.append(int(part))
        if not numeric or (wildcard and operator not in (None, "=")):
            raise ValueError("Invalid version constraint")
        lower = tuple((numeric + [0, 0])[:3])
        upper_parts = list(lower)
        index = len(numeric) - 1
        upper_parts[index] += 1
        upper_parts[index + 1:] = [0] * (2 - index)
        upper = tuple(upper_parts)
        if operator == "^":
            index = next((i for i, n in enumerate(lower) if n), len(numeric) - 1)
            upper_parts = list(lower)
            upper_parts[index] += 1
            upper_parts[index + 1:] = [0] * (2 - index)
            upper = tuple(upper_parts)
        elif operator == "~" and len(numeric) >= 2:
            upper = (lower[0], lower[1] + 1, 0)
        if operator == ">=":
            ok = version >= lower
        elif operator == ">":
            ok = version >= upper if len(numeric) < 3 else version > lower
        elif operator == "<":
            ok = version < lower
        elif operator == "<=":
            ok = version < upper if len(numeric) < 3 else version <= lower
        elif operator in ("^", "~") or len(numeric) < 3 or wildcard:
            ok = lower <= version < upper
        else:
            ok = version == lower
        if not ok:
            return False
    return True


def select_release(releases, channel, requested):
    candidates = []
    exact_tag = requested if PREVIEW.fullmatch(requested) else None
    for release in releases:
        tag = release.get("tag_name", "")
        preview_match = PREVIEW.fullmatch(tag)
        stable_match = VERSION.fullmatch(tag)
        if not (preview_match or stable_match) or release.get("draft"):
            continue
        preview = preview_match is not None
        if bool(release.get("prerelease")) != preview or preview != (channel == "preview"):
            continue
        match = preview_match or stable_match
        version = tuple(int(match[i] or 0) for i in range(1, 4))
        if version[0] != 3:
            continue
        if exact_tag:
            if tag != exact_tag:
                continue
        elif not matches_version(version, requested):
            continue
        candidates.append((version + (int(match[4]) if preview else 0,), release))
    if not candidates:
        raise ValueError("No matching official pCloud v3 release")
    release = max(candidates, key=lambda item: item[0])[1]
    assets = [
        a for a in release.get("assets", [])
        if re.fullmatch(r"pcloud-cli_3\.[A-Za-z0-9.+~-]+_arm64\.deb", a.get("name", ""))
    ]
    if len(assets) != 1:
        raise ValueError("Expected exactly one ARM64 Debian package")
    return {
        "tag": release["tag_name"],
        "url": assets[0]["browser_download_url"],
        "name": assets[0]["name"],
        "digest": assets[0].get("digest") or "",
    }


def legacy_source_version(source):
    """Read the version declared by the v2 console client."""
    match = re.search(r'static std::string version\s*=\s*"([^"]+)"', source)
    if not match or not re.fullmatch(r"2\.\d+\.\d+", match[1]):
        raise ValueError("Cannot identify the v2 source version")
    return match[1]


def select_legacy(sources, requested):
    """Select a version and the Git revision needed to resolve its boundary."""
    if not sources:
        raise ValueError("Empty v2 source history")
    candidates = {}
    previous = None
    current = None
    for source in sources:
        version = legacy_source_version(source["stdout"])
        revision = source["item"]
        if current is None:
            candidates[version] = {"version": version, "revision": revision}
        elif version != current:
            candidates.setdefault(version, {"version": version, "parent_of": previous})
        current, previous = version, revision
    matching = [
        (tuple(map(int, version.split("."))), candidate)
        for version, candidate in candidates.items()
        if matches_version(tuple(map(int, version.split("."))), requested)
    ]
    if not matching:
        raise ValueError("No matching version in the upstream 2.x history")
    return max(matching, key=lambda item: item[0])[1]


class FilterModule:
    def filters(self):
        return {
            "pcloudcc_select_release": select_release,
            "pcloudcc_legacy_source_version": legacy_source_version,
            "pcloudcc_select_legacy": select_legacy,
        }
