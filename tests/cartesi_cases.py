"""Fixed inputs for the Cartesi tools: every tool, both stacks. Used by the golden snapshot, the bash-execution
test and the schema checks. Addresses below are test fixtures, not facts the tools rely on."""

from __future__ import annotations

CUR = "cli-2.0.0-alpha.43"
OLD = "cli-2.0.0-alpha.42"  # superseded: unsupported
LEG = "cli-1.5"

APP = "0x" + "ab" * 20
USER = "0x" + "cd" * 20
TOKEN = "0x" + "ef" * 20
V1, V2 = "0x" + "11" * 20, "0x" + "22" * 20

# Devnet test tokens (as printed by each CLI's `address-book`)
TEST_TOKEN = "0x86EA17052C8e335Ad830B54EF566274EAB46B852"
TEST_USDC = "0x7a051EDffC0884cd88d4a377F4C87BE074CF6c81"
TEST_NFT = "0x0761b8e3aB06F458632974393C48765E6Ddc61bB"
TEST_MULTI = "0xAaE893D28b7645B5E09bc16688dddd451aC89C19"
LEG_TOKEN = "0x92C6bcA388E99d6B304f1Af3c3Cd749Ff0b591e2"
LEG_NFT = "0xc6582A9b48F211Fa8c2B5b16CB615eC39bcA653B"
LEG_MULTI = "0x04d724738873CB6a86328D2EbAEb2079D715e61e"
ERC20_PORTAL = "0x3332DE61a8BB9aC84893b2f552Fe81C9a6dC5419"
LEG_ERC20_PORTAL = "0x9C21AEb2093C32DDbC53eEF24B873BDCd1aDa1DB"

# Payloads built byte by byte (independently of the decoder under test)
ERC20_DEPOSIT = "0x" + TEST_TOKEN[2:].lower() + USER[2:] + (10**18).to_bytes(32, "big").hex() + "beef"
LEG_ERC20_DEPOSIT = "0x01" + LEG_TOKEN[2:].lower() + USER[2:] + (5).to_bytes(32, "big").hex()
VOUCHER = (
    "0x237a816f"
    + "00" * 12 + TOKEN[2:]
    + (0).to_bytes(32, "big").hex()
    + (96).to_bytes(32, "big").hex()
    + (68).to_bytes(32, "big").hex()
    + "a9059cbb" + "00" * 12 + USER[2:] + (7).to_bytes(32, "big").hex() + "00" * 28
)
NOTICE = "0xc258d6e5" + (32).to_bytes(32, "big").hex() + (5).to_bytes(32, "big").hex() + b"hello".hex() + "00" * 27

CASES: list[tuple[str, dict]] = [
    # detect_cartesi_stack
    ("detect_cartesi_stack", {"cli_version": "2.0.0-alpha.43"}),
    ("detect_cartesi_stack", {"cli_version": "2.0.0-alpha.43"}),  # superseded: upgrade, no rebuild
    ("detect_cartesi_stack", {"cli_version": "@cartesi/cli/1.5.0 linux-x64 node-v22.11.0"}),
    ("detect_cartesi_stack", {"cli_version": "2.0.0-alpha.38"}),
    ("detect_cartesi_stack", {"dockerfile": "ARG MACHINE_GUEST_TOOLS_VERSION=0.18.0\nFROM x"}),
    ("detect_cartesi_stack", {"dockerfile": "ARG MACHINE_EMULATOR_TOOLS_VERSION=0.14.1\n"}),
    ("detect_cartesi_stack", {"dockerfile": "ARG MACHINE_GUEST_TOOLS_VERSION=0.17.0\n"}),
    ("detect_cartesi_stack", {"cartesi_toml": 'sdk = "cartesi/sdk:0.12.0-alpha.45"\n[machine]\nram-length = "128Mi"\n'}),
    ("detect_cartesi_stack", {"package_json": '{"devDependencies": {"@cartesi/cli": "1.5.0"}}'}),
    # prepare_cartesi_command (current)
    ("prepare_cartesi_command", {"command": "create", "arguments": ["my-app"], "options": {"--template": "python"}}),
    ("prepare_cartesi_command", {"command": "build", "project_dir": "my-app"}),
    ("prepare_cartesi_command", {"command": "run", "options": {"--epoch-length": 10, "--block-time": 1, "--services": "explorer,bundler"}}),
    ("prepare_cartesi_command", {"command": "run", "options": {"-p": 6760, "--default-block": "safe"}}),
    ("prepare_cartesi_command", {"command": "send", "arguments": ["hello world"]}),
    ("prepare_cartesi_command", {"command": "send", "arguments": ["0xdeadbeef"], "options": {"--encoding": "hex", "--application": APP}}),
    ("prepare_cartesi_command", {"command": "send", "arguments": [f"{USER},100"], "options": {"--encoding": "abi", "--abi-params": "address,uint256"}}),
    ("prepare_cartesi_command", {"command": "deposit ether", "arguments": ["0.5"]}),
    ("prepare_cartesi_command", {"command": "deposit erc20", "arguments": ["1.5"], "options": {"--token": TEST_TOKEN}}),
    ("prepare_cartesi_command", {"command": "deposit erc20", "arguments": ["10"], "options": {"--token": TEST_USDC, "--exec-layer-data": "0xbeef"}}),
    ("prepare_cartesi_command", {"command": "deposit erc721", "arguments": ["7"], "options": {"--token": TEST_NFT}}),
    ("prepare_cartesi_command", {"command": "deposit erc1155-single", "arguments": ["1", "5"], "options": {"--token": TEST_MULTI}}),
    ("prepare_cartesi_command", {"command": "deposit erc1155-batch", "arguments": ["1,2", "3,4"], "options": {"--token": TEST_MULTI}}),
    ("prepare_cartesi_command", {"command": "withdraw", "options": {"--account": USER, "--yes": True}}),
    ("prepare_cartesi_command", {"command": "refund", "arguments": ["3"], "options": {"--yes": True}}),
    ("prepare_cartesi_command", {"command": "foreclose", "options": {"--yes": True}}),
    ("prepare_cartesi_command", {"command": "status"}),
    ("prepare_cartesi_command", {"command": "logs", "arguments": ["node"], "options": {"--follow": True}}),
    ("prepare_cartesi_command", {"command": "address-book", "options": {"--json": True}}),
    ("prepare_cartesi_command", {"command": "doctor"}),
    ("prepare_cartesi_command", {"command": "hash"}),
    ("prepare_cartesi_command", {"command": "shell"}),
    ("prepare_cartesi_command", {"command": "clean"}),
    # prepare_cartesi_command (legacy)
    ("prepare_cartesi_command", {"command": "send erc20", "options": {"--token": LEG_TOKEN, "--amount": "2"}, "stack": LEG}),
    ("prepare_cartesi_command", {"command": "send erc721", "options": {"--token": LEG_NFT, "--tokenId": "1"}, "stack": LEG}),
    ("prepare_cartesi_command", {"command": "send ether", "options": {"--amount": "0.1"}, "stack": "1.5.0"}),
    ("prepare_cartesi_command", {"command": "send generic", "options": {"--input": "hello"}, "stack": LEG}),
    ("prepare_cartesi_command", {"command": "run", "stack": LEG}),
    # prepare_contract_call
    ("prepare_contract_call", {"action": "add_input", "application_address": APP, "payload": "0x68656c6c6f"}),
    ("prepare_contract_call", {"action": "add_input", "payload": "0x"}),
    ("prepare_contract_call", {"action": "deposit_ether", "application_address": APP, "amount": "1000000000000000000"}),
    ("prepare_contract_call", {"action": "deposit_erc20", "application_address": APP, "token_address": TEST_TOKEN, "amount": "1000"}),
    ("prepare_contract_call", {"action": "deposit_erc721", "application_address": APP, "token_address": TEST_NFT, "token_id": "7"}),
    ("prepare_contract_call", {"action": "deposit_erc1155_single", "application_address": APP, "token_address": TEST_MULTI, "token_id": "1", "amount": "5"}),
    ("prepare_contract_call", {"action": "deposit_erc1155_batch", "application_address": APP, "token_address": TEST_MULTI, "token_ids": ["1", "2"], "amounts": ["3", "4"]}),
    ("prepare_contract_call", {"action": "deposit_erc20", "application_address": APP, "token_address": TOKEN, "amount": "1000", "chain_id": 11155111}),
    ("prepare_contract_call", {"action": "deposit_erc1155_single", "application_address": APP, "token_address": TOKEN, "token_id": "1", "amount": "2", "chain_id": 84532, "exec_layer_data": "0x01"}),
    ("prepare_contract_call", {"action": "deposit_erc20", "application_address": APP, "token_address": LEG_TOKEN, "amount": "5", "stack": LEG}),
    ("prepare_contract_call", {"action": "deposit_erc1155_single", "application_address": APP, "token_address": LEG_MULTI, "token_id": "1", "amount": "2", "stack": LEG}),
    ("prepare_contract_call", {"action": "relay_dapp_address", "application_address": APP, "stack": LEG}),
    ("prepare_contract_call", {"action": "add_input", "application_address": APP, "payload": "0x01", "chain_id": 1, "stack": LEG}),
    # prepare_output_execution
    ("prepare_output_execution", {"application_address": APP, "output_index": 3}),
    ("prepare_output_execution", {"output_index": 0, "kind": "notice"}),
    ("prepare_output_execution", {"application_address": APP, "output_index": 2, "kind": "delegate_call_voucher", "chain_id": 11155111}),
    ("prepare_output_execution", {"application_address": APP, "output_index": 0, "input_index": 4, "stack": LEG}),
    ("prepare_output_execution", {"application_address": APP, "output_index": 1, "input_index": 4, "kind": "notice", "stack": LEG}),
    # prepare_emergency_withdrawal
    ("prepare_emergency_withdrawal", {"application_address": APP, "account": USER, "input_index": 3}),
    ("prepare_emergency_withdrawal", {"application_address": APP, "stage": "withdraw", "chain_id": 11155111}),
    ("prepare_emergency_withdrawal", {"application_address": APP, "form": "contract", "input_index": 2}),
    ("prepare_emergency_withdrawal", {"application_address": APP, "stage": "refund", "form": "node_cli", "chain_id": 11155111, "input_index": 9}),
    # build_jsonrpc_request
    ("build_jsonrpc_request", {"method": "cartesi_getOutput", "params": {"application": "my-app", "output_index": 3}}),
    ("build_jsonrpc_request", {"method": "listOutputs", "params": {"application": APP, "executed": False, "limit": 10, "output_type": "0x237a816f"}}),
    ("build_jsonrpc_request", {"method": "cartesi_listEpochs", "params": {"application": "my-app", "status": ["CLAIM_SUBMITTED", "CLAIM_STAGED"]}}),
    ("build_jsonrpc_request", {"method": "cartesi_getNodeInfo"}),
    ("build_jsonrpc_request", {"method": "cartesi_getEpoch", "params": {"application": "my-app", "epoch_index": "0x2"}, "node_url": "http://127.0.0.1:10011/rpc"}),
    # prepare_inspect_request
    ("prepare_inspect_request", {"application": "my-app", "payload": "balance"}),
    ("prepare_inspect_request", {"application": APP, "payload": "0x01ff", "payload_encoding": "hex"}),
    ("prepare_inspect_request", {"payload": "it's \"quoted\""}),
    ("prepare_inspect_request", {"payload": "hello world", "stack": LEG}),
    ("prepare_inspect_request", {"application": "my-app", "payload": '["balance", "0xabc"]'}),
    # prepare_node_deployment
    ("prepare_node_deployment", {"application_name": "echo", "epoch_length": 100, "claim_staging_period": 50}),
    ("prepare_node_deployment", {"consensus": "quorum", "validators": [V1, V2], "chain_id": 84532}),
    ("prepare_node_deployment", {"consensus": "prt", "withdrawal": {"guardian": V1, "log2_leaves_per_account": 2, "log2_max_num_of_accounts": 10, "accounts_drive_start_index": 0, "withdrawal_output_builder": V2}}),
    ("prepare_node_deployment", {"chain_id": 421614, "application_owner": USER}),
    # encode_input / decode_payload
    ("encode_input", {"encoding": "hex", "value": "0xdeadbeef"}),
    ("encode_input", {"encoding": "string", "value": "hello"}),
    ("encode_input", {"encoding": "abi", "abi_types": "address to, uint256 amount", "values": [USER, "100"]}),
    ("encode_input", {"encoding": "abi-packed", "abi_types": "address,uint16,bool", "values": [USER, 7, True]}),
    ("encode_input", {"encoding": "abi", "function_signature": "transfer(address,uint256)", "values": [USER, "5"]}),
    ("encode_input", {"encoding": "abi", "abi_types": "uint256[],string", "values": [["1", "2"], "a,b"]}),
    ("encode_input", {"encoding": "string", "value": "hi", "stack": LEG}),
    ("encode_input", {"encoding": "string", "value": "true"}),  # JSON-looking text must stay text
    ("encode_input", {"encoding": "string", "value": '{"op": "buy", "qty": 1}'}),
    ("decode_payload", {"payload": ERC20_DEPOSIT, "msg_sender": ERC20_PORTAL}),
    ("decode_payload", {"payload": VOUCHER}),
    ("decode_payload", {"payload": NOTICE}),
    ("decode_payload", {"payload": "0x" + (5).to_bytes(32, "big").hex() + "00" * 12 + USER[2:], "kind": "abi", "abi_types": "uint256,address"}),
    ("decode_payload", {"payload": LEG_ERC20_DEPOSIT, "msg_sender": LEG_ERC20_PORTAL, "stack": LEG}),
    # sequencer
    ("sequencer_build_userop", {"application_address": APP, "sender": USER, "nonce": 0, "max_fee": 1409, "data": "0x01"}),
    ("sequencer_build_userop", {"application_address": APP, "sender": USER, "nonce": 7, "max_fee": 2000, "data": "0x", "chain_id": 11155111, "sequencer_url": "https://seq.example"}),
    ("sequencer_submission_plan", {"application_address": APP, "sender": USER}),
    ("sequencer_submission_plan", {}),
    ("sequencer_devnet_plan", {"application_address": APP, "batch_submitter_address": V1}),
    ("sequencer_devnet_plan", {"rpc_url": "http://anvil:8545"}),
    ("explain_sequencer_error", {"http_status": 422, "code": "EXECUTION_REJECTED", "message": "bad nonce: expected 7, got 6"}),
    ("explain_sequencer_error", {"exit_code": 20}),
]

# (tool, args, text the error must contain)
INVALID_CASES: list[tuple[str, dict, str]] = [
    ("detect_cartesi_stack", {}, "at least one"),
    ("detect_cartesi_stack", {"cartesi_toml": "sdk = ["}, "not valid TOML"),
    ("prepare_cartesi_command", {"command": "deploy-now"}, "not a command"),
    ("prepare_cartesi_command", {"command": "run", "options": {"--bogus": 1}}, "has no option --bogus"),
    ("prepare_cartesi_command", {"command": "run", "options": {"--default-block": "pending"}}, "must be one of"),
    ("prepare_cartesi_command", {"command": "run", "options": {"--services": "explorer,nope"}}, "--services"),
    ("prepare_cartesi_command", {"command": "deposit"}, "needs a subcommand"),
    ("prepare_cartesi_command", {"command": "deposit erc20", "arguments": ["1"], "options": {"--token": "0x12; rm -rf /"}}, "20-byte hex address"),
    ("prepare_cartesi_command", {"command": "deposit ether", "arguments": ["1", "2"]}, "at most 1"),
    ("prepare_cartesi_command", {"command": "refund"}, "needs 1 argument"),
    ("prepare_cartesi_command", {"command": "deposit ether", "arguments": ["$(id)"]}, "decimal"),
    ("prepare_cartesi_command", {"command": "send erc20", "options": {"--amount": "1"}, "stack": LEG}, "needs --token"),
    ("prepare_cartesi_command", {"command": "run", "stack": "2.0.0-alpha.38"}, "not supported"),
    ("prepare_cartesi_command", {"command": "run", "stack": "cli-9.9"}, "Unknown stack"),
    ("prepare_cartesi_command", {"command": "run", "stack": OLD}, "not supported"),
    ("prepare_contract_call", {"action": "deposit_erc20", "token_address": TOKEN, "amount": "1", "chain_id": 1}, "no code"),
    ("prepare_contract_call", {"action": "deposit_erc20", "token_address": TOKEN}, "needs: amount"),
    ("prepare_contract_call", {"action": "add_input", "payload": "0xabc"}, "even number"),
    ("prepare_contract_call", {"action": "add_input", "payload": "0x" + "00" * 70000}, "at most"),
    ("prepare_contract_call", {"action": "relay_dapp_address"}, "does not exist"),
    ("prepare_contract_call", {"action": "add_input", "payload": "0x", "chain_id": 999}, "no deployments"),
    ("prepare_output_execution", {"output_index": 0, "stack": LEG}, "input_index"),
    ("prepare_output_execution", {"output_index": 0, "input_index": 0, "kind": "delegate_call_voucher", "stack": LEG}, "do not exist"),
    ("prepare_output_execution", {"output_index": -1}, "between"),
    ("prepare_emergency_withdrawal", {"stack": LEG}, "no emergency withdrawal"),
    ("prepare_emergency_withdrawal", {"form": "cli", "chain_id": 11155111}, "devnet only"),
    ("build_jsonrpc_request", {"method": "cartesi_getEverything"}, "not a method"),
    ("build_jsonrpc_request", {"method": "cartesi_getOutput", "params": {"application": "a", "output_index": "0x1", "applicationAddress": "x"}}, "no parameter"),
    ("build_jsonrpc_request", {"method": "cartesi_getOutput", "params": {"output_index": 1}}, "requires `application`"),
    ("build_jsonrpc_request", {"method": "cartesi_listEpochs", "params": {"application": "a", "status": "DONE"}}, "does not match"),
    ("build_jsonrpc_request", {"method": "cartesi_listOutputs", "params": {"application": "a", "limit": 0}}, ">= 1"),
    ("build_jsonrpc_request", {"method": "cartesi_getOutput", "stack": LEG}, "GraphQL"),
    ("prepare_inspect_request", {"payload": "0xzz", "payload_encoding": "hex"}, "hex"),
    ("prepare_inspect_request", {"application": "bad app!", "payload": "x"}, "application"),
    ("prepare_node_deployment", {"chain_id": 31337}, "needs no deployment"),
    ("prepare_node_deployment", {"consensus": "quorum"}, "at least one validator"),
    ("prepare_node_deployment", {"chain_id": 1}, "no code"),
    ("prepare_node_deployment", {"stack": LEG}, "not covered"),
    ("prepare_node_deployment", {"withdrawal": {"guardian": V1}}, "exactly these keys"),
    ("encode_input", {"encoding": "abi", "values": ["1"]}, "abi_types"),
    ("encode_input", {"encoding": "abi", "abi_types": "uint8", "values": ["300"]}, "out of range"),
    ("encode_input", {"encoding": "hex", "value": "0x1"}, "even number"),
    ("decode_payload", {"payload": "0xzz"}, "0x-hex"),
    ("decode_payload", {"payload": "0x01", "msg_sender": USER}, "not a portal"),
    ("decode_payload", {"payload": "0x0102", "kind": "erc20"}, "too short"),
    ("decode_payload", {"payload": "0x01"}, "Could not tell"),
    ("sequencer_build_userop", {"application_address": APP, "sender": USER, "nonce": 0, "max_fee": 70000, "data": "0x"}, "max_fee"),
    ("sequencer_build_userop", {"application_address": APP, "sender": USER, "nonce": 2**32, "max_fee": 1, "data": "0x"}, "nonce"),
    ("sequencer_build_userop", {"application_address": APP, "sender": USER, "nonce": 0, "max_fee": 1, "data": "0x" + "00" * 2000}, "4096"),
    ("sequencer_build_userop", {"application_address": APP, "sender": USER, "nonce": 0, "max_fee": 1, "data": "0x", "stack": LEG}, "no app-specific sequencer"),
    ("explain_sequencer_error", {}, "Pass http_status"),
]
