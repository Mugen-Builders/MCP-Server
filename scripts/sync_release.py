#!/usr/bin/env python3
"""Fill `src/stacks/<id>/upstream/` and `lock.json` from the upstream artifacts a manifest names.

    uv run python scripts/sync_release.py cli-2.0.0-alpha.42        # sync one stack
    uv run python scripts/sync_release.py --all --check              # verify nothing would change
    uv run python scripts/sync_release.py --all --recheck-chain      # refresh the on-chain code checks

The script never edits `manifest.yaml`. It reads the manifest's `upstream:` section, downloads each source
(GitHub release assets and tagged files, npm packages, files inside pinned Docker images), records their
sha256, extracts only what the manifest asks for, and writes everything deterministically, so a re-run gives a
byte-identical `lock.json`.

On-chain code checks (`eth_getCode`) are cached in `contracts/deployments.json` and only refreshed with
`--recheck-chain` or for an address that has no result yet. RPC endpoints default to public ones; override one
with `SYNC_RPC_<chain_id>=<url>` (the URL is never written anywhere).

The CLI command tree is captured by installing the pinned CLI in a throwaway Docker container (or from the
package's oclif manifest for CLI 1.x).
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.stacks import abi as abi_mod  # noqa: E402
from src.stacks.clihelp import normalize_oclif_manifest, parse_cobra_help, parse_commander_help  # noqa: E402
from src.stacks.registry import STACKS_DIR, canonical_upstream_hash  # noqa: E402

# Public, keyless RPC endpoints used only for read-only eth_getCode checks. Override per chain with
# SYNC_RPC_<chain_id>. These are tooling defaults, not stack facts.
DEFAULT_RPCS = {
    1: "https://ethereum-rpc.publicnode.com",
    10: "https://optimism-rpc.publicnode.com",
    8453: "https://base-rpc.publicnode.com",
    42161: "https://arbitrum-one-rpc.publicnode.com",
    11155111: "https://ethereum-sepolia-rpc.publicnode.com",
    11155420: "https://optimism-sepolia-rpc.publicnode.com",
    84532: "https://base-sepolia-rpc.publicnode.com",
    421614: "https://arbitrum-sepolia-rpc.publicnode.com",
}
USER_AGENT = "cartesi-mcp-sync-release"


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def dump_json(data: Any) -> bytes:
    return (json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------


class Fetcher:
    def __init__(self, cache: Path):
        self.cache = cache
        cache.mkdir(parents=True, exist_ok=True)
        self.http = httpx.Client(follow_redirects=True, timeout=120, headers={"user-agent": USER_AGENT})

    def _cached(self, name: str, url: str, fetch) -> bytes:
        key = sha256(url.encode())[:16]
        path = self.cache / f"{key}-{name}"
        if path.exists():
            return path.read_bytes()
        log(f"  fetch {url}")
        data = fetch()
        path.write_bytes(data)
        return data

    def _get(self, url: str) -> bytes:
        r = self.http.get(url)
        r.raise_for_status()
        return r.content

    def source(self, src: dict) -> tuple[bytes, dict]:
        kind = src["kind"]
        if kind in ("github_asset", "deb_cli"):
            url = f"https://github.com/{src['repo']}/releases/download/{src['tag']}/{src['asset']}"
            data = self._cached(src["asset"], url, lambda: self._get(url))
        elif kind == "github_file":
            url = f"https://raw.githubusercontent.com/{src['repo']}/{src['tag']}/{src['path']}"
            data = self._cached(Path(src["path"]).name, url, lambda: self._get(url))
        elif kind in ("npm_package", "npm_cli"):
            meta_url = f"https://registry.npmjs.org/{src['package']}/{src['version']}"
            meta = json.loads(self._cached("npm-meta.json", meta_url, lambda: self._get(meta_url)))
            url = meta["dist"]["tarball"]
            data = self._cached(Path(url).name, url, lambda: self._get(url))
            integrity = meta["dist"].get("integrity", "")
            if integrity.startswith("sha512-"):
                digest = base64.b64encode(hashlib.sha512(data).digest()).decode()
                if digest != integrity[len("sha512-") :]:
                    raise SystemExit(f"npm integrity mismatch for {src['package']}@{src['version']}")
        elif kind == "docker_file":
            image = src["image"]
            if "@sha256:" not in image:
                raise SystemExit(f"docker_file source must pin an image digest: {image}")
            url = f"docker://{image}{src['path']}"

            def pull() -> bytes:
                return subprocess.run(
                    ["docker", "run", "--rm", "--network", "none", "--entrypoint", "cat", image, src["path"]],
                    check=True,
                    capture_output=True,
                ).stdout

            data = self._cached(Path(src["path"]).name, url, pull)
        else:
            raise SystemExit(f"unknown source kind {kind!r}")
        return data, {"url": url, "sha256": sha256(data), "bytes": len(data)}


# ---------------------------------------------------------------------------
# Archives
# ---------------------------------------------------------------------------


def tar_members(data: bytes) -> dict[str, bytes]:
    out = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        for m in tar.getmembers():
            if m.isfile():
                f = tar.extractfile(m)
                if f is not None:
                    out[m.name.removeprefix("./")] = f.read()
    return out


def find_artifact(members: dict[str, bytes], name: str) -> dict:
    """Find `<name>.sol/<name>.json` in a forge out/ or hardhat artifacts tree."""
    hits = [p for p in members if p.endswith(f"/{name}.sol/{name}.json") or p == f"{name}.sol/{name}.json"]
    if len(hits) != 1:
        raise SystemExit(f"artifact {name}: expected exactly one match, found {hits}")
    return json.loads(members[hits[0]])


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------


def abi_file(name: str, source_key: str, abi: list, forge_ids: dict[str, str] | None) -> dict:
    ids = {abi_mod.signature(i): abi_mod.selector_of(i) for i in abi if i.get("type") == "function"}
    if forge_ids is not None:
        theirs = {sig: "0x" + sel for sig, sel in forge_ids.items()}
        if theirs != ids:
            raise SystemExit(f"{name}: computed selectors differ from the artifact's methodIdentifiers")
    return {"contract": name, "source": source_key, "abi": abi, "method_identifiers": ids}


def build_abis(spec: dict, blobs: dict[str, bytes], out: dict[str, bytes]) -> None:
    src_key, fmt, dest = spec["source"], spec["format"], spec["dest"]
    data = blobs[src_key]
    if fmt == "forge":
        members = tar_members(data)
        for name in spec["contracts"]:
            art = find_artifact(members, name)
            out[f"{dest}/{name}.json"] = dump_json(abi_file(name, src_key, art["abi"], art.get("methodIdentifiers")))
    elif fmt == "hardhat-npm":
        members = tar_members(data)
        for name in spec["contracts"]:
            art = find_artifact({k: v for k, v in members.items() if "/export/artifacts/" in k}, name)
            out[f"{dest}/{name}.json"] = dump_json(abi_file(name, src_key, art["abi"], None))
    elif fmt == "hardhat-export":
        export = json.loads(data)
        for name in spec["contracts"]:
            out[f"{dest}/{name}.json"] = dump_json(abi_file(name, src_key, export["contracts"][name]["abi"], None))
    else:
        raise SystemExit(f"unknown abi format {fmt!r}")


def collect_deployments(specs: list[dict], blobs: dict[str, bytes]) -> dict[int, dict[str, dict]]:
    """-> {chain_id: {contract: {"address", "sources"}}}"""
    chains: dict[int, dict[str, dict]] = {}

    def add(chain: int, name: str, address: str, src: str) -> None:
        entry = chains.setdefault(chain, {}).setdefault(name, {"address": address, "sources": []})
        if entry["address"].lower() != address.lower():
            raise SystemExit(f"address conflict for {name} on {chain}: {entry['address']} vs {address} ({src})")
        if src not in entry["sources"]:
            entry["sources"].append(src)

    for spec in specs:
        src, fmt = spec["source"], spec["format"]
        only = set(spec.get("only", [])) or None
        data = blobs[src]
        if fmt == "forge-deployments":
            for path, raw in sorted(tar_members(data).items()):
                parts = path.split("/")
                if len(parts) >= 3 and parts[-3] == "deployments" and parts[-1].endswith(".json"):
                    chain = int(parts[-2])
                    if spec.get("chain") is not None and chain != spec["chain"]:
                        continue
                    d = json.loads(raw)
                    name = d.get("contractName") or parts[-1][: -len(".json")]
                    if only is None or name in only:
                        add(chain, name, d["address"], src)
        elif fmt == "hardhat-npm":
            for path, raw in sorted(tar_members(data).items()):
                if "/export/abi/" in path and path.endswith(".json"):
                    d = json.loads(raw)
                    for name, c in d["contracts"].items():
                        if only is None or name in only:
                            add(int(d["chainId"]), name, c["address"], src)
        elif fmt == "hardhat-export":
            d = json.loads(data)
            for name, c in d["contracts"].items():
                if only is None or name in only:
                    add(int(d["chainId"]), name, c["address"], src)
        else:
            raise SystemExit(f"unknown deployments format {fmt!r}")
    return chains


def devnet_code(state_blob: bytes, member: str | None) -> dict[str, bool]:
    if member:
        members = tar_members(state_blob)
        hits = [p for p in members if p == member or p.endswith("/" + member)]
        if len(hits) != 1:
            raise SystemExit(f"devnet state {member}: expected one match, found {hits}")
        state = json.loads(members[hits[0]])
    else:
        state = json.loads(state_blob)
    accounts = state.get("accounts", state)
    return {a.lower(): bool(v.get("code") and v["code"] not in ("0x", "")) for a, v in accounts.items()}


def rpc_url(chain: int) -> str:
    url = os.environ.get(f"SYNC_RPC_{chain}") or DEFAULT_RPCS.get(chain)
    if not url:
        raise SystemExit(f"no RPC for chain {chain}; set SYNC_RPC_{chain}")
    return url


def check_chain(http: httpx.Client, chain: int, addresses: list[str]) -> tuple[int, dict[str, bool]]:
    url = rpc_url(chain)
    r = http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []})
    r.raise_for_status()
    got = int(r.json()["result"], 16)
    if got != chain:
        raise SystemExit(f"RPC for chain {chain} reports chain id {got}")
    r = http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []})
    block = int(r.json()["result"], 16)
    out: dict[str, bool] = {}
    for start in range(0, len(addresses), 20):
        batch = addresses[start : start + 20]
        req = [
            {"jsonrpc": "2.0", "id": i, "method": "eth_getCode", "params": [a, hex(block)]} for i, a in enumerate(batch)
        ]
        r = http.post(url, json=req)
        r.raise_for_status()
        resp = {x["id"]: x for x in r.json()}
        for i, a in enumerate(batch):
            if "result" not in resp.get(i, {}):
                raise SystemExit(f"eth_getCode failed on chain {chain} for {a}: {resp.get(i)}")
            out[a.lower()] = resp[i]["result"] not in ("0x", "0x0", "")
    return block, out


def build_deployments(
    up: dict, blobs: dict[str, bytes], previous: dict | None, recheck: bool, http: httpx.Client
) -> bytes:
    chains = collect_deployments(up["outputs"]["deployments"], blobs)
    names = {int(k): v for k, v in up.get("chain_names", {}).items()}
    prev_chains = (previous or {}).get("chains", {})
    devnet = up["outputs"].get("devnet_state")
    devnet_chain = devnet["chain"] if devnet else None
    result: dict[str, Any] = {"chains": {}}
    today = dt.date.today().isoformat()
    for chain in sorted(chains):
        contracts = chains[chain]
        prev = prev_chains.get(str(chain), {})
        prev_codes = {
            (n, c["address"].lower()): c.get("code") for n, c in prev.get("contracts", {}).items() if "code" in c
        }
        entry: dict[str, Any] = {"name": names.get(chain, str(chain)), "contracts": {}}
        if chain == devnet_chain:
            codes = devnet_code(blobs[devnet["source"]], devnet.get("member"))
            entry["checked_against"] = f"devnet state from source '{devnet['source']}'"
            for n, c in sorted(contracts.items()):
                entry["contracts"][n] = {**c, "code": codes.get(c["address"].lower(), False)}
        else:
            missing = [n for n, c in contracts.items() if (n, c["address"].lower()) not in prev_codes]
            if recheck or missing:
                log(f"  eth_getCode on chain {chain} ({len(contracts)} addresses)")
                block, codes = check_chain(http, chain, sorted({c["address"] for c in contracts.values()}))
                entry["checked_at_block"] = block
                entry["checked_on"] = today
                for n, c in sorted(contracts.items()):
                    entry["contracts"][n] = {**c, "code": codes[c["address"].lower()]}
            else:
                entry["checked_at_block"] = prev.get("checked_at_block")
                entry["checked_on"] = prev.get("checked_on")
                for n, c in sorted(contracts.items()):
                    entry["contracts"][n] = {**c, "code": prev_codes[(n, c["address"].lower())]}
        result["chains"][str(chain)] = entry
    return dump_json(result)


# ---------------------------------------------------------------------------
# CLI capture
# ---------------------------------------------------------------------------


class Container:
    def __init__(self, image: str, network: bool = True):
        if "@sha256:" not in image:
            raise SystemExit(f"runner image must pin a digest: {image}")
        self.name = f"mcp-sync-cli-{os.getpid()}-{sha256(image.encode())[:6]}"
        self.image = image
        self.network = network

    def __enter__(self) -> Container:
        net = [] if self.network else ["--network", "none"]
        subprocess.run(
            ["docker", "run", "-d", "--rm", *net, "--name", self.name, self.image, "sleep", "1800"],
            check=True,
            capture_output=True,
        )
        return self

    def __exit__(self, *exc) -> None:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)

    def run(self, *args: str, check: bool = True) -> str:
        p = subprocess.run(
            ["docker", "exec", "-w", "/tmp", "-e", "NO_COLOR=1", self.name, *args], capture_output=True, text=True
        )
        if check and p.returncode != 0:
            raise SystemExit(f"{' '.join(args)} failed: {p.stderr.strip()[:400]}")
        return p.stdout


def capture_deb_cli(src: dict, blob: bytes, out: dict[str, bytes], dest: str) -> None:
    """Run a Go (cobra) CLI shipped in a release .deb inside a throwaway container and record its command tree."""
    binary = src["binary"]
    with Container(src["runner_image"], network=False) as c:
        with tempfile.NamedTemporaryFile(suffix=".deb") as tmp:
            tmp.write(blob)
            tmp.flush()
            subprocess.run(["docker", "cp", tmp.name, f"{c.name}:/tmp/pkg.deb"], check=True, capture_output=True)
        c.run("dpkg-deb", "-x", "/tmp/pkg.deb", "/tmp/pkg")
        exe = f"/tmp/pkg/usr/bin/{binary}"
        commands: dict[str, Any] = {}

        def walk(path: list[str]) -> None:
            page = parse_cobra_help(c.run(exe, *path, "--help"))
            commands[" ".join(path)] = page
            for sub in page["subcommands"]:
                walk([*path, sub["name"]])

        walk([])
    out[f"{dest}/commands.json"] = dump_json(
        {"cli": binary, "version": src["tag"], "format": "cobra", "commands": commands}
    )


def capture_cli(src: dict, blob: bytes, out: dict[str, bytes], dest: str) -> None:
    package, version, fmt = src["package"], src["version"], src["help"]
    with Container(src["runner_image"]) as c:
        log(f"  install {package}@{version} in a throwaway container")
        c.run("npm", "install", "-g", "--silent", "--no-fund", "--no-audit", f"{package}@{version}")
        reported = c.run("cartesi", "--version").strip()
        if version not in reported:
            raise SystemExit(f"installed CLI reports {reported!r}, expected {version}")
        if fmt == "commander":
            commands: dict[str, Any] = {}

            def walk(path: list[str]) -> None:
                page = parse_commander_help(c.run("cartesi", *path, "--help"))
                if path:
                    commands[" ".join(path)] = page
                else:
                    commands[""] = page
                for sub in page["subcommands"]:
                    walk([*path, sub["name"]])

            walk([])
        elif fmt == "oclif-manifest":
            members = tar_members(blob)
            commands = normalize_oclif_manifest(json.loads(members["package/oclif.manifest.json"]))
        else:
            raise SystemExit(f"unknown cli help format {fmt!r}")
        book = json.loads(c.run("cartesi", "address-book", "--json"))
    for key in src.get("address_book_exclude", []):
        book.pop(key, None)
    out[f"{dest}/commands.json"] = dump_json({"cli": package, "version": version, "format": fmt, "commands": commands})
    out[f"{dest}/address-book.json"] = dump_json({"cli": package, "version": version, "contracts": book})


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def sync(stack_id: str, fetcher: Fetcher, check: bool, recheck: bool) -> bool:
    stack_dir = STACKS_DIR / stack_id
    manifest = yaml.safe_load((stack_dir / "manifest.yaml").read_text())
    up = manifest["upstream"]
    log(f"[{stack_id}]")

    blobs: dict[str, bytes] = {}
    sources: dict[str, dict] = {}
    for key, src in sorted(up["sources"].items()):
        blobs[key], sources[key] = fetcher.source(src)

    out: dict[str, bytes] = {}
    for spec in up["outputs"].get("abis", []):
        build_abis(spec, blobs, out)
    for spec in up["outputs"].get("files", []):
        out[spec["dest"]] = blobs[spec["source"]]
    if "cli" in up["outputs"]:
        spec = up["outputs"]["cli"]
        capture_cli(up["sources"][spec["source"]], blobs[spec["source"]], out, spec["dest"])
    if "node_cli" in up["outputs"]:
        spec = up["outputs"]["node_cli"]
        capture_deb_cli(up["sources"][spec["source"]], blobs[spec["source"]], out, spec["dest"])
    if "deployments" in up["outputs"]:
        dep_path = stack_dir / "upstream" / "contracts" / "deployments.json"
        previous = json.loads(dep_path.read_text()) if dep_path.exists() else None
        out["contracts/deployments.json"] = build_deployments(up, blobs, previous, recheck, fetcher.http)

    lock = {
        "schema_version": 1,
        "stack": stack_id,
        "upstream_sha256": canonical_upstream_hash(up),
        "sources": sources,
        "files": {f"upstream/{p}": sha256(b) for p, b in sorted(out.items())},
    }
    out_full = {f"upstream/{p}": b for p, b in out.items()}
    out_full["lock.json"] = dump_json(lock)

    existing = {
        str(p.relative_to(stack_dir)): p.read_bytes()
        for p in stack_dir.rglob("*")
        if p.is_file() and (p.name == "lock.json" or "upstream" in p.relative_to(stack_dir).parts)
    }
    changed = sorted(k for k in out_full if existing.get(k) != out_full[k])
    stale = sorted(k for k in existing if k not in out_full)
    if check:
        for k in changed:
            log(f"  would change: {k}")
        for k in stale:
            log(f"  would remove: {k}")
        ok = not changed and not stale
        log("  up to date" if ok else "  OUT OF DATE")
        return ok
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp) / "upstream"
        for rel, data in out_full.items():
            if rel.startswith("upstream/"):
                p = staging / rel[len("upstream/") :]
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
        target = stack_dir / "upstream"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(staging, target)
    (stack_dir / "lock.json").write_bytes(out_full["lock.json"])
    log(f"  wrote {len(out_full) - 1} upstream files ({len(changed)} changed, {len(stale)} removed)")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("stacks", nargs="*", help="stack ids (directories under src/stacks)")
    ap.add_argument("--all", action="store_true", help="sync every stack")
    ap.add_argument("--check", action="store_true", help="exit 1 if a sync would change anything; write nothing")
    ap.add_argument("--recheck-chain", action="store_true", help="refresh every on-chain code check")
    ap.add_argument("--cache", default=os.environ.get("SYNC_CACHE", str(Path.home() / ".cache" / "cartesi-mcp-sync")))
    args = ap.parse_args()
    ids = sorted(p.name for p in STACKS_DIR.iterdir() if (p / "manifest.yaml").exists()) if args.all else args.stacks
    if not ids:
        ap.error("name a stack or pass --all")
    fetcher = Fetcher(Path(args.cache))
    ok = all([sync(i, fetcher, args.check, args.recheck_chain) for i in ids])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
