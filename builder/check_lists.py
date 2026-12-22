#!/usr/bin/env python3
"""Sanity checks on freshly built lists before they are published.

    python3 builder/check_lists.py <new dist dir> <published lists dir>

Fails (exit 1) if a list is missing, its checksum is wrong, it shrank a lot
compared with the published one (a broken or truncated download), or a Safari
blocker would go over its rule limit. Writes changed=true/false to
$GITHUB_OUTPUT when it runs in GitHub Actions.
"""
import hashlib
import json
import os
import sys
from pathlib import Path

LIMIT = 150_000
MAIN_ROOM = 100        # "Always use HTTPS" rules + allowed sites, added by the app
PLUS_ROOM = 10_000     # the user's own rules, added by the app
MIN_RATIO = 0.7        # a list may not lose more than 30% of its rules at once

new_dir, old_dir = Path(sys.argv[1]), Path(sys.argv[2])
new = json.loads((new_dir / "manifest.json").read_text())["lists"]
old = json.loads((old_dir / "manifest.json").read_text())["lists"]
errors = []

for key, entry in old.items():
    if key not in new:
        errors.append(f"{key}: missing from the new build")
for key, entry in new.items():
    data = (new_dir / entry["file"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        errors.append(f"{key}: checksum does not match the manifest")
    if len(json.loads(data)) != entry["rules"]:
        errors.append(f"{key}: rule count does not match the manifest")
    before = old.get(key, {}).get("rules")
    if before and entry["rules"] < before * MIN_RATIO:
        errors.append(f"{key}: {entry['rules']} rules, was {before}")
    print(f"{key}: {before} -> {entry['rules']} rules")

rules = lambda k: new.get(k, {}).get("rules", 0)
main = rules("ads") + sum(e["rules"] for k, e in new.items() if k.startswith("region-")) + MAIN_ROOM
plus = rules("privacy") + rules("annoyances") + PLUS_ROOM
print(f"ClearPage blocker, every language on: {main} rules; ClearPage Plus: {plus} rules")
if main > LIMIT:
    errors.append(f"ClearPage blocker would have {main} rules, over {LIMIT}")
if plus > LIMIT:
    errors.append(f"ClearPage Plus would have {plus} rules, over {LIMIT}")

if errors:
    print("\n".join("ERROR " + e for e in errors))
    sys.exit(1)

changed = any(new[k]["sha256"] != old.get(k, {}).get("sha256") for k in new)
print("changed" if changed else "no changes")
if "GITHUB_OUTPUT" in os.environ:
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write(f"changed={'true' if changed else 'false'}\n")
