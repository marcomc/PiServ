"""Inspect managed path identities on the target without reading file contents."""

import json
import os
import subprocess
import sys
from collections import defaultdict


def canonical_paths(paths):
    """Keep GNU realpath -m semantics for missing leaves and symlink parents."""
    raw = subprocess.check_output(
        ["/usr/bin/realpath", "--canonicalize-missing", "--zero", "--", *paths]
    )
    *names, end = raw.split(b"\0")
    if end or len(names) != len(paths) or not all(names):
        raise ValueError("Incomplete realpath response")
    return dict(zip(paths, map(os.fsdecode, names)))


def overlaps(left, right):
    return os.path.commonpath((left, right)) in (left, right)


def distinct_outputs(outputs, canonical, link, target):
    groups = defaultdict(list)
    for path in outputs:
        groups[canonical[path]].append(path)
    return all(
        len(group) == 1 or (len(group) == 2 and set(group) == {link, target})
        for group in groups.values()
    )


def inode(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino


def inspect(link, marker, target, roots, staging, outputs, core=None):
    parent = os.path.dirname(link)
    paths = list(dict.fromkeys([parent, *roots, staging, *outputs]))
    if core:
        paths.append(core)
    canonical = canonical_paths(paths)
    # Compare the link location, not the executable it currently points to.
    locations = [
        os.path.join(canonical[parent], os.path.basename(path))
        for path in (link, marker)
    ]
    checks = {
        "separate_core": not core or not any(
            overlaps(canonical[core], other) for other in
            [*locations, *(canonical[path] for path in [*roots, staging, *outputs])]
        ),
        "link_outside_roots": not any(
            overlaps(location, canonical[root])
            for location in locations
            for root in [*roots, staging]
        ),
        "distinct_outputs": distinct_outputs(outputs, canonical, link, target),
        "staging_outside_roots": not any(
            overlaps(canonical[staging], canonical[root]) for root in roots
        ),
        "staging_outside_outputs": not any(
            overlaps(canonical[staging], canonical[path]) for path in outputs
        ),
        "canonical_parent": canonical[parent] == parent,
    }
    if not all(checks.values()):
        return checks

    # Keep duplicate declarations in the comparisons, but inspect each leaf once.
    identities = {path: inode(path) for path in paths}
    if core and identities[core] is not None:
        checks["separate_core"] = all(identities[core] != identities[path] for path in paths if path != core)
    output_ids = [identities[path] for path in outputs if identities[path] is not None]
    checks["distinct_staging_inode"] = identities[staging] is None or all(
        identities[staging] != identities[path] for path in [*roots, *outputs]
    )
    checks["distinct_output_inodes"] = len(output_ids) == len(set(output_ids))
    return checks


if __name__ == "__main__":
    print(json.dumps(inspect(**json.load(sys.stdin))))
