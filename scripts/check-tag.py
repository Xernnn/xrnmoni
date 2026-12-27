#!/usr/bin/env python3
"""Say whether a release tag is the version in the files: python scripts/check-tag.py v1.2.3

The packages are named after the tag, and update.bat compares that name with the version inside
the one installed, so a tag that ran ahead of the files would be offered as an update for ever."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def versions(root=ROOT):
    with open(os.path.join(root, "agent", "agent.py"), encoding="utf-8") as f:
        agent = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M).group(1)
    with open(os.path.join(root, "extension", "manifest.json"), encoding="utf-8") as f:
        return {"agent/agent.py": agent, "extension/manifest.json": json.load(f)["version"]}


if __name__ == "__main__":
    tag = sys.argv[1]
    wrong = [f"{path} says {version}" for path, version in versions().items() if "v" + version != tag]
    if wrong:
        sys.exit(f"The tag is {tag}, but {' and '.join(wrong)}.")
    print(f"{tag} is the version in the files.")
