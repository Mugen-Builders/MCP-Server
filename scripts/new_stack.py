#!/usr/bin/env python3
"""Scaffold a NEW stack directory from an existing one, or bump the sequencer of an existing stack.

    uv run python scripts/new_stack.py cli-2.0.0-alpha.43 --from cli-2.0.0-alpha.42 --cli 2.0.0-alpha.43 \
        [--sdk 0.12.0-alpha.46] [--node v2.0.0-alpha.15] [--contracts v3.0.0-alpha.11] [--prt v3.0.0-alpha.7]
    uv run python scripts/new_stack.py --sequencer-bump cli-2.0.0-alpha.42 --sequencer v0.1.0-alpha.12

A new stack starts with status `unsupported` and the old stack's hand-set facts: a person reviews every fact,
runs `scripts/sync_release.py <id>` and the tests, and flips the status when the pairing is confirmed. Tags are
replaced inside the `upstream:` section (asset names included), so the sync fetches the new release artifacts.
The source directory is never modified (except the sequencer section with --sequencer-bump).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
STACKS = ROOT / "src" / "stacks"


def _swap(text: str, old: str, new: str) -> str:
    """Replace a version everywhere it appears as a whole token (tags and asset names)."""
    if not old or old == new:
        return text
    return re.sub(rf"(?<![\w.]){re.escape(old)}(?![\w])", new, text)


def scaffold(args: argparse.Namespace) -> int:
    src = STACKS / args.source
    dst = STACKS / args.new_id
    if not (src / "manifest.yaml").exists():
        raise SystemExit(f"no stack {args.source}")
    if dst.exists():
        raise SystemExit(f"{dst} already exists; stacks are never overwritten")
    old = yaml.safe_load((src / "manifest.yaml").read_text())
    comps = old["components"]
    text = (src / "manifest.yaml").read_text()
    swaps = [
        (comps["cli"]["version"], args.cli),
        (comps.get("sdk", {}).get("version"), args.sdk),
        (comps.get("runtime", {}).get("version"), args.sdk),
        (comps.get("rollups_node", {}).get("tag"), args.node),
        (comps.get("rollups_contracts", {}).get("tag"), args.contracts),
        (comps.get("prt_contracts", {}).get("tag"), args.prt),
    ]
    for old_v, new_v in swaps:
        if new_v:
            text = _swap(text, old_v, new_v)
            text = _swap(text, old_v.lstrip("v"), new_v.lstrip("v"))
    text = re.sub(r"^id: .*$", f"id: {args.new_id}", text, count=1, flags=re.M)
    text = re.sub(r"^status: .*$", "status: unsupported   # flip to supported after review", text, count=1, flags=re.M)
    header = (
        f"# SCAFFOLDED from {args.source} by scripts/new_stack.py: every hand-set fact below was copied from the old stack\n"
        "# and must be re-verified against the new release before this stack is marked supported.\n"
    )
    dst.mkdir()
    (dst / "manifest.yaml").write_text(header + text)
    print(f"created {dst.relative_to(ROOT)}; next: scripts/sync_release.py {args.new_id} --recheck-chain, review, tests")
    return 0


def sequencer_bump(args: argparse.Namespace) -> int:
    path = STACKS / args.stack / "manifest.yaml"
    data = yaml.safe_load(path.read_text())
    old = data["components"]["sequencer"]["tag"]
    if old == args.sequencer:
        print("already at", old)
        return 0
    text = _swap(path.read_text(), old, args.sequencer)
    path.write_text(text)
    print(f"bumped the sequencer of {args.stack}: {old} -> {args.sequencer}; next: scripts/sync_release.py {args.stack}, review the sequencer section")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("new_id", nargs="?")
    ap.add_argument("--from", dest="source")
    ap.add_argument("--cli")
    ap.add_argument("--sdk")
    ap.add_argument("--node")
    ap.add_argument("--contracts")
    ap.add_argument("--prt")
    ap.add_argument("--sequencer-bump", dest="stack")
    ap.add_argument("--sequencer")
    args = ap.parse_args()
    if args.stack:
        if not args.sequencer:
            ap.error("--sequencer-bump needs --sequencer <tag>")
        return sequencer_bump(args)
    if not (args.new_id and args.source and args.cli):
        ap.error("give NEW_ID, --from and --cli")
    return scaffold(args)


if __name__ == "__main__":
    sys.exit(main())
