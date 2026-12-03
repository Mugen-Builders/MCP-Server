"""Pydantic models for a stack manifest (`src/stacks/<id>/manifest.yaml`) and its `lock.json`.

The manifest holds the facts upstream does not publish in machine-readable form, plus the references
`scripts/sync_release.py` uses to fetch the ones it does. Every model forbids unknown keys, so a typo in a
manifest fails at startup instead of silently dropping a fact.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


StackStatus = Literal["supported", "legacy", "unsupported"]
Generation = Literal["v1", "v2"]


class Detect(_Strict):
    cli_versions: list[str] = Field(default_factory=list, description="exact CLI versions")
    cli_major_minor: list[str] = Field(default_factory=list, description='"1.5" matches any 1.5.x')
    dockerfile_args: dict[str, list[str]] = Field(default_factory=dict, description="Dockerfile ARG -> versions of this stack")
    family_dockerfile_arg: str | None = Field(default=None, description="ARG whose presence marks this stack's generation")
    sdk_images: list[str] = Field(default_factory=list, description="cartesi.toml `sdk` image of this stack")


class Account(_Strict):
    index: int
    address: str
    role: str


class TestToken(_Strict):
    deployment: str  # contract name in the deployments / ABI
    standard: str
    decimals: int | None = None  # ERC-20 only (source: the token contract)
    mint: str | None = None  # signature; checked against the ABI
    mint_self: str | None = None
    mint_batch: str | None = None  # ERC-1155 batch mint signature; checked against the ABI
    setup_from: str | None = None  # account role that must mint/transfer on legacy devnets
    setup: str | None = None  # signature of the setup call (legacy: transfer/safeMint/mintBatch)


class Devnet(_Strict):
    chain_id: int
    host: str = "127.0.0.1"
    port: int
    port_fallback: int = 0
    chain_url: str  # {host} {port} placeholders allowed
    jsonrpc_url: str | None = None
    graphql_url: str | None = None
    inspect_url: str
    service_paths: dict[str, str] = Field(default_factory=dict)
    optional_services: list[str] = Field(default_factory=list)
    signing_note: str
    accounts: dict[str, Account]
    test_tokens: dict[str, TestToken] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class CommandNote(_Strict):
    summary: str | None = None
    notes: list[str] = Field(default_factory=list)
    requires_project_dir: bool = False
    devnet_only: bool = False


class Cli(_Strict):
    binary: str = "cartesi"
    install: str
    config_file: str | None = None
    config_keys: list[str] = Field(default_factory=list)
    address_book_names: dict[str, str] = Field(default_factory=dict, description="address-book name -> deployment name")
    devnet_only_contracts: list[str] = Field(default_factory=list)
    commands: dict[str, CommandNote] = Field(default_factory=dict)
    wallet_note: str | None = None
    amount_note: str | None = None
    notes: list[str] = Field(default_factory=list)


class FunctionRef(_Strict):
    contract: str
    function: str  # name, or full signature when overloaded
    approve: str | None = None  # approval step kind: erc20 | erc721 | erc1155 | None


class RemovedFunction(_Strict):
    contract: str
    signature: str
    selector: str
    removed_in: str


class PackedField(_Strict):
    name: str
    type: str  # address | uint256 | bool (1 byte)


class Layout(_Strict):
    portal: str | None = None
    packed: list[PackedField]
    rest: Literal["raw", "abi", "none"] = "raw"
    rest_name: str | None = None
    rest_types: list[PackedField] = Field(default_factory=list)


class Contracts(_Strict):
    application_contract: str  # ABI name of the app contract (IApplication / CartesiDApp)
    outputs_contract: str | None = None  # ABI name with Voucher/Notice/DelegateCallVoucher encodings
    portals: dict[str, FunctionRef]
    removed_functions: list[RemovedFunction] = Field(default_factory=list)
    input_rules: list[str] = Field(default_factory=list)
    payload_layouts: dict[str, Layout]
    payload_notes: list[str] = Field(default_factory=list)
    output_siblings: int | None = None
    max_input_bytes: int | None = None
    erc20_decimals_note: str | None = None
    factories: dict[str, str] = Field(default_factory=dict)  # role -> contract
    withdrawal_config: str | None = None
    live_chain_group: list[str] = Field(default_factory=list, description="deployment sources trusted for live chains")


class Endpoint(_Strict):
    purpose: str
    body: str
    rule: str | None = None


class Guest(_Strict):
    rollup_http: dict[str, Endpoint]
    metadata_fields: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class JsonRpc(_Strict):
    rules: dict[str, str]
    error_notes: dict[str, str] = Field(default_factory=dict)
    returns: dict[str, str] = Field(default_factory=dict)
    status_notes: dict[str, str] = Field(default_factory=dict)
    executed_outputs_sync: str | None = None


class GraphQl(_Strict):
    url_note: str
    queries: dict[str, str]
    notes: list[str] = Field(default_factory=list)


class Node(_Strict):
    version_note: str | None = None
    jsonrpc_url: str | None = None
    inspect_url: str | None = None
    telemetry: str | None = None
    default_block: str | None = None
    jsonrpc: JsonRpc | None = None
    graphql: GraphQl | None = None


class Inspect(_Strict):
    method: Literal["POST", "GET"]
    request: str
    response: str
    notes: list[str] = Field(default_factory=list)
    errors: str | None = None
    max_bytes: int | None = None


class OutputExecution(_Strict):
    execute: str  # function name on the application contract
    validate_fn: str | None = Field(default=None, alias="validate")
    was_executed: str | None = None
    proof_source: str
    notes: list[str] = Field(default_factory=list)


class Deploy(_Strict):
    local: str
    default_chain_id: int | None = None  # where prepare_node_deployment targets by default
    template_path: str | None = None
    live_command: str | None = None
    withdrawal_config_json: str | None = None
    live_flags: list[str] = Field(default_factory=list)
    node_process: str | None = None
    required_env: list[str] = Field(default_factory=list)
    defaults: list[str] = Field(default_factory=list)
    upgrade_note: str | None = None
    no_such_variables: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class Deprecation(_Strict):
    what: str
    replacement: str
    note: str | None = None


class SequencerErr(_Strict):
    status: int
    code: str | None = None
    meaning: str
    action: str


class SequencerExit(_Strict):
    code: int
    meaning: str
    action: str


class Sequencer(_Strict):
    status: Literal["experimental", "supported"]
    version: str
    public_url: str
    internal_listener: str
    public_routes: list[str]
    excluded_routes: list[str] = Field(default_factory=list)
    eip712: dict[str, Any]
    body_limit_bytes: int
    fee_note: str
    nonce_note: str
    errors: list[SequencerErr]
    exit_codes: list[SequencerExit]
    subcommands: list[str]
    env: dict[str, list[str]]
    fee_oracle_note: str
    gotchas: list[str]
    flow_rules: list[str]
    notes: list[str] = Field(default_factory=list)


class Manifest(_Strict):
    schema_version: Literal[1]
    id: str
    status: StackStatus
    generation: Generation
    title: str
    released: str | None = None
    detect: Detect
    components: dict[str, dict[str, str]]
    upgrade_to: str | None = None
    devnet: Devnet
    cli: Cli
    contracts: Contracts
    outputs: OutputExecution
    guest: Guest
    node: Node
    inspect: Inspect
    deploy: Deploy
    deprecations: list[Deprecation] = Field(default_factory=list)
    sequencer: Sequencer | None = None
    sources: list[str] = Field(default_factory=list, description="human-readable provenance")
    upstream: dict[str, Any]


class LockSource(_Strict):
    url: str
    sha256: str
    bytes: int


class Lock(_Strict):
    schema_version: Literal[1]
    stack: str
    upstream_sha256: str
    sources: dict[str, LockSource]
    files: dict[str, str]
