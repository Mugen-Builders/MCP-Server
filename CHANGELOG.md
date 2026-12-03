# Changelog

## 0.3.0 (unreleased)

### Cartesi tools: new surface (breaking)

The 13 Cartesi tools were replaced by 14 tools built on versioned stack manifests. Clients discover tools when they connect, so the old names were **removed, not aliased**.

| Removed | Use instead |
|---|---|
| `identify_cartesi_project_version` | `detect_cartesi_stack` |
| `prepare_cartesi_create_command`, `prepare_cartesi_build_command`, `prepare_cartesi_run_command` | `prepare_cartesi_command` (`create`, `build`, `run`, ...) |
| `send_input_to_application` | `prepare_cartesi_command` (`send`) on the devnet, `prepare_contract_call` (`add_input`) on live chains |
| `prepare_eth_deposit_instructions`, `prepare_erc20_deposit_instructions`, `prepare_erc721_deposit_instructions`, `prepare_erc1155_deposit_instructions`, `prepare_erc1155_batch_deposit_instructions` | `prepare_cartesi_command` (`deposit ...`) or `prepare_contract_call` (`deposit_*`) |
| `prepare_voucher_execution_instructions` | `prepare_output_execution` |
| `get_cartesi_jsonrpc_api_reference` | `build_jsonrpc_request` and the resource `cartesi://stack/{id}/jsonrpc` |
| `get_cartesi_app_logic_guidance` | The resource `cartesi://stack/{id}/app-guide` and the prompt `build_cartesi_app` |

New tools: `prepare_emergency_withdrawal`, `prepare_inspect_request`, `prepare_node_deployment`, `encode_input`, `decode_payload`, `sequencer_build_userop`, `sequencer_submission_plan`, `sequencer_devnet_plan`, `explain_sequencer_error`.

Other changes to the Cartesi tools:

- Every Cartesi tool takes `stack` (a stack id or a CLI version) and returns a typed result (`PreparedPlan`, `StackDetection`, `DecodedPayload`), so clients get structured content.
- New resources:
  - `cartesi://stacks`, `cartesi://stack/{id}/manifest`, `/jsonrpc`, `/contracts/{chain_id}`, `/abi/{contract}`;
  - `/cli`, `/node-cli`, `/sequencer/openapi`, `/app-guide`.
- New prompts: `deposit_and_withdraw_flow`, `execute_voucher_flow`, `deploy_application`, `emergency_withdrawal_flow`, `sequencer_quickstart`, `build_cartesi_app`.
- The supported stack is now **CLI 2.0.0-alpha.43**, which has the same SDK, node and contracts as alpha.42. alpha.42 is answered with an upgrade notice, and CLI 1.5 stays legacy.

### Stack manifests

- Release facts moved out of Python into `src/stacks/<id>/`. Each stack directory holds:
  - `manifest.yaml`, the hand-set facts;
  - `upstream/`, files generated from release artifacts (ABIs, deployments checked on-chain, node OpenRPC, CLI and node-CLI command trees, sequencer OpenAPI);
  - `lock.json`, with checksums verified at startup.
- `scripts/sync_release.py` fills a stack from upstream. It is deterministic, so a re-sync is byte-identical.
- `scripts/check_drift.py` and `scripts/new_stack.py`, with the `drift.yaml` workflow, propose new stacks when upstream releases move.

### Local stdio mode

- `cartesi-mcp --stdio` runs a database-free server: the Cartesi tools, resources and prompts, plus `local_detect_stack`, `local_node_query`, `local_get_output_proof`, `local_inspect`, `local_decode_input` and `local_sequencer_status`.
- It reaches loopback hosts only by default, never signs anything, and applies timeouts, an overall deadline and size caps.

### Tests and CI

- Chain-level tests (`tests/chain`) run the generated devnet commands with real `cast` against anvil loaded with the release's devnet state.
- New workflows: `stacks.yaml` (re-sync check) and `drift.yaml` (upstream releases); `ci.yaml` gained a chain job.

## 0.2.0 (unreleased)

- MCP Python SDK 2.3 in stateless HTTP mode.
- Package layout and the `cartesi-mcp` entry point.
- Tests and CI.
- A sweep of 43 review findings in the knowledge and Cartesi halves.
