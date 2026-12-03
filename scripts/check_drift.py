#!/usr/bin/env python3
"""Compare the newest upstream releases with the stacks this server ships, and say what to do.

    uv run python scripts/check_drift.py                 # human-readable report
    uv run python scripts/check_drift.py --json out.json --github-output "$GITHUB_OUTPUT"

Watches the npm `alpha` dist-tag of @cartesi/cli and the GitHub releases (prereleases included) of
rollups-node, rollups-contracts, dave, sequencer and machine-guest-tools. Pairing is decided by the CLI: a new CLI
alpha is a candidate for a NEW stack directory (the existing one is never edited). A contracts or PRT release that
no CLI pairs with yet is informational. A sequencer release whose rollups-contracts pin matches the default stack is
a candidate for a sequencer bump. This script only reads public APIs; the workflow decides what to open.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tarfile
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.stacks.registry import default_stack, load_stacks  # noqa: E402

WATCH = {
    "rollups_node": "cartesi/rollups-node",
    "rollups_contracts": "cartesi/rollups-contracts",
    "prt_contracts": "cartesi/dave",
    "sequencer": "cartesi/sequencer",
    "machine_guest_tools": "cartesi/machine-guest-tools",
}


def _client() -> httpx.Client:
    headers = {"user-agent": "cartesi-mcp-drift", "accept": "application/vnd.github+json"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["authorization"] = f"Bearer {token}"
    return httpx.Client(headers=headers, timeout=30, follow_redirects=True)


def latest_release(http: httpx.Client, repo: str) -> dict[str, Any] | None:
    r = http.get(f"https://api.github.com/repos/{repo}/releases", params={"per_page": 20})
    r.raise_for_status()
    releases = [x for x in r.json() if not x.get("draft")]
    if not releases:
        return None
    newest = max(releases, key=lambda x: x.get("published_at") or "")
    return {"tag": newest["tag_name"], "published_at": newest.get("published_at"), "prerelease": newest.get("prerelease"), "url": newest.get("html_url")}


def cli_pins(http: httpx.Client, version: str) -> dict[str, Any]:
    """Best-effort pins from the CLI bundle (minified constants); a person confirms them in the PR."""
    meta = http.get(f"https://registry.npmjs.org/@cartesi/cli/{version}").json()
    blob = http.get(meta["dist"]["tarball"]).content
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        member = next((m for m in tar.getmembers() if m.name.endswith("dist/index.js")), None)
        text = tar.extractfile(member).read().decode("utf-8", "replace") if member else ""  # type: ignore[union-attr]
    pins: dict[str, Any] = {}
    m = re.search(r'="(\d+\.\d+\.\d+(?:-[\w.]+)?)",[\w$]+="cartesi/sdk"', text)
    if m:
        pins["sdk"] = m.group(1)
    m = re.search(r'"cartesi/sdk",[\w$]+=(\d+)', text)
    if m:
        pins["devnet_port"] = int(m.group(1))
    m = re.search(r"prerelease/sdk-\d+", text)
    if m:
        pins["templates_branch"] = m.group(0)
    return pins


def sequencer_contracts_pin(http: httpx.Client, tag: str) -> str | None:
    r = http.get(f"https://raw.githubusercontent.com/cartesi/sequencer/{tag}/toolchain-pins.env")
    if r.status_code != 200:
        return None
    m = re.search(r"^ROLLUPS_CONTRACTS_VERSION=(\S+)", r.text, re.M)
    return m.group(1) if m else None


def _norm(tag: str | None) -> str:
    return (tag or "").lstrip("v")


def check() -> dict[str, Any]:
    load_stacks()
    cur = default_stack()
    comps = cur.manifest.components
    report: dict[str, Any] = {"default_stack": cur.id, "findings": [], "actions": {"new_stack": None, "sequencer_bump": None, "info": []}}
    with _client() as http:
        tags = http.get("https://registry.npmjs.org/-/package/@cartesi/cli/dist-tags").json()
        alpha = tags.get("alpha")
        shipped_cli = comps["cli"]["version"]
        report["cli"] = {"alpha": alpha, "latest": tags.get("latest"), "shipped": shipped_cli}
        known_versions = {v for s in load_stacks().values() for v in s.manifest.detect.cli_versions}
        if alpha and alpha not in known_versions:
            pins = cli_pins(http, alpha)
            report["findings"].append({"component": "cli", "shipped": shipped_cli, "upstream": alpha, "kind": "new_stack", "pins": pins})
            report["actions"]["new_stack"] = {"id": f"cli-{alpha}", "from": cur.id, "cli_version": alpha, "pins": pins}
        for key, repo in WATCH.items():
            rel = latest_release(http, repo)
            if rel is None:
                continue
            shipped = comps.get(key, {}).get("tag") or comps.get(key, {}).get("version")
            if _norm(rel["tag"]) == _norm(shipped):
                continue
            finding = {"component": key, "repo": repo, "shipped": shipped, "upstream": rel["tag"], "published_at": rel["published_at"], "url": rel["url"]}
            if key == "sequencer":
                pin = sequencer_contracts_pin(http, rel["tag"])
                finding["contracts_pin"] = pin
                ours = _norm(comps["rollups_contracts"]["tag"])
                if pin and _norm(pin) == ours:
                    finding["kind"] = "sequencer_bump"
                    report["actions"]["sequencer_bump"] = {"stack": cur.id, "tag": rel["tag"]}
                else:
                    finding["kind"] = "info"
                    finding["why"] = f"pins rollups-contracts {pin}, the default stack uses {ours}: needs a new stack"
            else:
                finding["kind"] = "info"
                finding["why"] = "no CLI release pairs this version yet" if key != "rollups_node" else "a new node release becomes a stack when a CLI pairs it"
            report["findings"].append(finding)
            if finding["kind"] == "info":
                report["actions"]["info"].append(finding)
    return report


def markdown(report: dict[str, Any]) -> str:
    lines = [f"## Upstream drift against `{report['default_stack']}`", ""]
    if not report["findings"]:
        lines.append("Everything matches the shipped stacks.")
    for f in report["findings"]:
        lines.append(f"- **{f['component']}**: shipped `{f.get('shipped')}`, upstream `{f['upstream']}` ({f['kind']}). {f.get('why', '')}".rstrip())
        if f.get("pins"):
            lines.append(f"  - bundled pins read from the CLI: `{json.dumps(f['pins'])}` (confirm by hand)")
    lines += ["", "A person reviews and merges every change; existing stack directories are never edited."]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--json", help="write the report as JSON to this file")
    ap.add_argument("--markdown", help="write the report as Markdown to this file")
    ap.add_argument("--github-output", help="append step outputs for GitHub Actions to this file")
    args = ap.parse_args()
    report = check()
    md = markdown(report)
    print(md)
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1))
    if args.markdown:
        Path(args.markdown).write_text(md + "\n")
    if args.github_output:
        ns, sb = report["actions"]["new_stack"], report["actions"]["sequencer_bump"]
        with open(args.github_output, "a") as fh:
            fh.write(f"new_stack={ns['id'] if ns else ''}\n")
            fh.write(f"new_cli={ns['cli_version'] if ns else ''}\n")
            fh.write(f"sequencer_tag={sb['tag'] if sb else ''}\n")
            fh.write(f"has_info={'true' if report['actions']['info'] else 'false'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
