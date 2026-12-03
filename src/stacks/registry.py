"""Load, verify and query the per-stack manifests.

At startup every `src/stacks/<id>/` directory is loaded: the manifest is validated with Pydantic, every upstream
file is checked against `lock.json`, and the manifest's references are cross-checked against the upstream ABIs,
OpenRPC spec and CLI tree. Any failure raises `StackError`, which stops the server: a broken manifest never
reaches users.
"""

from __future__ import annotations

import hashlib
import json
import re
from functools import cache, cached_property
from pathlib import Path
from typing import Any

import yaml

from src.stacks import abi as abi_mod
from src.stacks.schema import Lock, Manifest, StackStatus

STACKS_DIR = Path(__file__).resolve().parent
_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")


class StackError(RuntimeError):
    """A manifest, lock or upstream file is invalid or inconsistent."""


def canonical_upstream_hash(upstream: dict) -> str:
    return hashlib.sha256(json.dumps(upstream, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Stack:
    def __init__(self, directory: Path):
        self.dir = directory
        try:
            raw = yaml.safe_load((directory / "manifest.yaml").read_text())
            self.manifest = Manifest.model_validate(raw)
        except Exception as exc:
            raise StackError(f"{directory.name}/manifest.yaml is invalid: {exc}") from exc
        try:
            self.lock = Lock.model_validate_json((directory / "lock.json").read_text())
        except Exception as exc:
            raise StackError(f"{directory.name}/lock.json is missing or invalid: {exc}") from exc

    # -- identity ----------------------------------------------------------

    @property
    def id(self) -> str:
        return self.manifest.id

    @property
    def status(self) -> StackStatus:
        return self.manifest.status

    @property
    def generation(self) -> str:
        return self.manifest.generation

    @property
    def is_legacy(self) -> bool:
        return self.manifest.generation == "v1"

    @property
    def cli_version(self) -> str:
        return self.manifest.components["cli"]["version"]

    # -- upstream files ----------------------------------------------------

    def _read(self, rel: str) -> bytes:
        path = self.dir / "upstream" / rel
        if f"upstream/{rel}" not in self.lock.files:
            raise StackError(f"{self.id}: upstream/{rel} is not in lock.json")
        return path.read_bytes()

    def has_upstream(self, rel: str) -> bool:
        return f"upstream/{rel}" in self.lock.files

    def upstream_text(self, rel: str) -> str:
        return self._read(rel).decode()

    def upstream_json(self, rel: str) -> Any:
        return json.loads(self._read(rel))

    @cached_property
    def openrpc(self) -> dict | None:
        return self.upstream_json("node/jsonrpc-discover.json") if self.has_upstream("node/jsonrpc-discover.json") else None

    @cached_property
    def commands(self) -> dict[str, Any]:
        return self.upstream_json("cli/commands.json")["commands"]

    @cached_property
    def node_commands(self) -> dict[str, Any]:
        rel = "node-cli/commands.json"
        return self.upstream_json(rel)["commands"] if self.has_upstream(rel) else {}

    @cached_property
    def address_book(self) -> dict[str, str]:
        return self.upstream_json("cli/address-book.json")["contracts"]

    @cached_property
    def deployments(self) -> dict[str, Any]:
        return self.upstream_json("contracts/deployments.json")["chains"]

    @cached_property
    def _abis(self) -> dict[str, dict]:
        out = {}
        for rel in self.lock.files:
            if "/abi/" in rel and rel.endswith(".json"):
                d = json.loads((self.dir / rel).read_bytes())
                if d["contract"] in out:
                    raise StackError(f"{self.id}: ABI {d['contract']} appears twice")
                out[d["contract"]] = d
        return out

    def abi_names(self) -> list[str]:
        return sorted(self._abis)

    def abi(self, contract: str) -> list[dict]:
        try:
            return self._abis[contract]["abi"]
        except KeyError as exc:
            raise StackError(f"{self.id}: no ABI for {contract}") from exc

    # -- functions ---------------------------------------------------------

    def function(self, contract: str, name_or_sig: str) -> dict:
        """An ABI function by name (must be unique) or by canonical signature."""
        items = [i for i in self.abi(contract) if i.get("type") == "function"]
        if "(" in name_or_sig:
            hits = [i for i in items if abi_mod.signature(i) == name_or_sig]
        else:
            hits = [i for i in items if i["name"] == name_or_sig]
        if len(hits) != 1:
            raise StackError(f"{self.id}: {contract}.{name_or_sig} matches {len(hits)} ABI functions")
        return hits[0]

    def signature(self, contract: str, name_or_sig: str) -> str:
        return abi_mod.signature(self.function(contract, name_or_sig))

    def cast_signature(self, contract: str, name_or_sig: str) -> str:
        """`name(types)(returns)` for `cast call`, `name(types)` when there is no return value."""
        item = self.function(contract, name_or_sig)
        outs = abi_mod.output_types(item)
        return abi_mod.signature(item) + (f"({outs})" if outs else "")

    def selector(self, contract: str, name_or_sig: str) -> str:
        return abi_mod.selector_of(self.function(contract, name_or_sig))

    def has_signature(self, contract: str, sig: str) -> bool:
        return any(abi_mod.signature(i) == sig for i in self.abi(contract) if i.get("type") == "function")

    # -- addresses ---------------------------------------------------------

    def chain_ids(self) -> list[int]:
        return sorted(int(c) for c in self.deployments)

    def chain_name(self, chain_id: int) -> str:
        entry = self.deployments.get(str(chain_id))
        return entry["name"] if entry else str(chain_id)

    def deployment(self, contract: str, chain_id: int) -> dict | None:
        chain = self.deployments.get(str(chain_id))
        return chain["contracts"].get(contract) if chain else None

    def address(self, contract: str, chain_id: int) -> str | None:
        """The contract's address on a chain, only if code was confirmed there."""
        d = self.deployment(contract, chain_id)
        return d["address"] if d and d.get("code") else None

    def listed_address(self, contract: str, chain_id: int) -> str | None:
        d = self.deployment(contract, chain_id)
        return d["address"] if d else None

    def chains_with_code(self, contract: str) -> list[int]:
        return [c for c in self.chain_ids() if self.address(contract, c)]

    def chains_listed_without_code(self, contract: str) -> list[int]:
        return [c for c in self.chain_ids() if self.deployment(contract, c) and not self.address(contract, c)]

    def chain_check(self, chain_id: int) -> dict:
        entry = self.deployments.get(str(chain_id), {})
        return {k: entry.get(k) for k in ("checked_at_block", "checked_on", "checked_against") if entry.get(k)}

    def devnet_address(self, name: str) -> str:
        """Address-book name (TestToken, Erc20Portal, ...) -> devnet address."""
        book = self.address_book
        if name in book:
            return book[name]
        deployment = self.manifest.cli.address_book_names.get(name, name)
        addr = self.address(deployment, self.manifest.devnet.chain_id)
        if not addr:
            raise StackError(f"{self.id}: no devnet address for {name}")
        return addr

    # -- devnet ------------------------------------------------------------

    def devnet_url(self, template: str | None, port: int | None = None, **extra: str) -> str | None:
        if template is None:
            return None
        d = self.manifest.devnet
        return template.format(host=d.host, port=port or d.port, **extra)

    def account(self, role: str):
        return self.manifest.devnet.accounts[role]

    # -- CLI ---------------------------------------------------------------

    def command(self, path: str) -> dict | None:
        return self.commands.get(path)

    def command_paths(self) -> list[str]:
        return sorted(p for p in self.commands if p)

    def option(self, path: str, flag: str) -> dict | None:
        cmd = self.command(path) or {}
        for o in [*cmd.get("options", []), *cmd.get("global_options", [])]:
            if flag in (o.get("long"), o.get("short")):
                return o
        return None

    def node_command(self, path: str) -> dict | None:
        return self.node_commands.get(path)

    def node_option(self, path: str, flag: str) -> dict | None:
        cmd = self.node_command(path) or {}
        for o in [*cmd.get("options", []), *cmd.get("global_options", [])]:
            if flag in (o.get("long"), o.get("short")):
                return o
        return None

    # -- JSON-RPC ----------------------------------------------------------

    def jsonrpc_methods(self) -> list[dict]:
        return list((self.openrpc or {}).get("methods", []))

    def jsonrpc_method(self, name: str) -> dict | None:
        return next((m for m in self.jsonrpc_methods() if m["name"] == name), None)

    def openrpc_schema(self, name: str) -> dict:
        return (self.openrpc or {}).get("components", {}).get("schemas", {}).get(name, {})

    def openrpc_errors(self) -> dict[str, dict]:
        return (self.openrpc or {}).get("components", {}).get("errors", {})

    # -- verification ------------------------------------------------------

    def verify(self) -> None:
        m = self.manifest
        if m.id != self.dir.name:
            raise StackError(f"{self.dir.name}: manifest id is {m.id!r}")
        if self.lock.stack != m.id:
            raise StackError(f"{m.id}: lock.json belongs to {self.lock.stack!r}")
        if self.lock.upstream_sha256 != canonical_upstream_hash(m.upstream):
            raise StackError(f"{m.id}: manifest `upstream:` changed since the last sync; run scripts/sync_release.py")
        upstream_dir = self.dir / "upstream"
        on_disk = {str(p.relative_to(self.dir)) for p in upstream_dir.rglob("*") if p.is_file()}
        listed = set(self.lock.files)
        if on_disk - listed:
            raise StackError(f"{m.id}: files not in lock.json: {sorted(on_disk - listed)}")
        for rel, digest in self.lock.files.items():
            path = self.dir / rel
            if not path.is_file():
                raise StackError(f"{m.id}: {rel} is missing")
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise StackError(f"{m.id}: {rel} does not match lock.json")
        self._verify_references()

    def _verify_references(self) -> None:
        m = self.manifest
        problems: list[str] = []

        def check(cond: bool, msg: str) -> None:
            if not cond:
                problems.append(msg)

        for kind, ref in m.contracts.portals.items():
            try:
                self.function(ref.contract, ref.function)
            except StackError as exc:
                problems.append(f"portal {kind}: {exc}")
        for removed in m.contracts.removed_functions:
            check(
                not self.has_signature(removed.contract, removed.signature),
                f"removed function {removed.signature} is still in the {removed.contract} ABI",
            )
            from src.stacks.keccak import selector

            check(selector(removed.signature) == removed.selector, f"selector of {removed.signature} is not {removed.selector}")
        app = m.contracts.application_contract
        for fn in filter(None, (m.outputs.execute, m.outputs.validate_fn, m.outputs.was_executed)):
            try:
                self.function(app, fn)
            except StackError as exc:
                problems.append(f"outputs: {exc}")
        if m.contracts.outputs_contract:
            for enc in ("Voucher", "Notice", "DelegateCallVoucher"):
                try:
                    self.function(m.contracts.outputs_contract, enc)
                except StackError as exc:
                    problems.append(f"output encoding: {exc}")
        if m.deploy.default_chain_id is not None:
            check(str(m.deploy.default_chain_id) in self.deployments, f"deploy.default_chain_id {m.deploy.default_chain_id} has no deployments")
        for role, contract in m.contracts.factories.items():
            check(contract in self._abis, f"factory {role}: no ABI for {contract}")
        for name, token in m.devnet.test_tokens.items():
            for sig in filter(None, (token.mint, token.mint_self, token.mint_batch, token.setup)):
                check(self.has_signature(token.deployment, sig), f"test token {name}: {sig} not in the ABI")
            check(name in self.address_book, f"test token {name} is not in the CLI address book")
        for role in ("node_signer", "default_sender"):
            check(role in m.devnet.accounts, f"devnet account role {role} is missing")
        for name, layout in m.contracts.payload_layouts.items():
            if layout.portal:
                check(layout.portal in self._abis, f"payload layout {name}: unknown portal {layout.portal}")
            for f in [*layout.packed, *layout.rest_types]:
                try:
                    abi_mod.normalize_type(f.type)
                except abi_mod.AbiError as exc:
                    problems.append(f"payload layout {name}: {exc}")
        for path in m.cli.commands:
            check(path in self.commands, f"cli note for unknown command {path!r}")
        if m.generation == "v2":
            check(self.openrpc is not None, "v2 stack without node/jsonrpc-discover.json")
            check(m.node.jsonrpc is not None, "v2 stack without node.jsonrpc")
            names = {x["name"] for x in self.jsonrpc_methods()}
            for method in (m.node.jsonrpc.returns if m.node.jsonrpc else {}):
                check(method in names, f"jsonrpc note for unknown method {method}")
        else:
            check(m.node.graphql is not None, "v1 stack without node.graphql")
        for chain_id, chain in self.deployments.items():
            for name, d in chain["contracts"].items():
                check("code" in d, f"no on-chain check result for {name} on {chain_id}")
        check(str(m.devnet.chain_id) in self.deployments, "devnet chain missing from deployments.json")
        if problems:
            raise StackError(f"{m.id}: " + "; ".join(problems))


def _version_key(stack: Stack) -> tuple:
    """Semver precedence: a release sorts after its prereleases; prerelease identifiers compare left to right,
    numeric ones numerically and below alphanumeric ones (so alpha.43 < beta.1 < rc.1 < release)."""
    m = _SEMVER.match(stack.cli_version)
    if not m:
        return (0, 0, 0, 0, ())
    pre = m.group(4)
    if pre is None:
        tail: tuple = (1, ())
    else:
        tail = (0, tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), *tail)


@cache
def load_stacks() -> dict[str, Stack]:
    stacks: dict[str, Stack] = {}
    for d in sorted(STACKS_DIR.iterdir()):
        if (d / "manifest.yaml").is_file():
            s = Stack(d)
            s.verify()
            stacks[s.id] = s
    if not any(s.status == "supported" for s in stacks.values()):
        raise StackError("no stack has status 'supported'")
    for s in stacks.values():
        target = s.manifest.upgrade_to
        if target is not None and (target not in stacks or stacks[target].status != "supported"):
            raise StackError(f"{s.id}: upgrade_to {target!r} is not a supported stack")
    return stacks


def get_stack(stack_id: str) -> Stack:
    stacks = load_stacks()
    if stack_id not in stacks:
        raise StackError(f"unknown stack {stack_id!r}; known: {', '.join(stacks)}")
    return stacks[stack_id]


def default_stack() -> Stack:
    """The newest stack with status `supported`."""
    supported = [s for s in load_stacks().values() if s.status == "supported"]
    return max(supported, key=_version_key)


def stacks_by_status(status: str) -> list[Stack]:
    return sorted((s for s in load_stacks().values() if s.status == status), key=_version_key, reverse=True)
