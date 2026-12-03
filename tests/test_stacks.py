"""Stack manifests: validation, lock integrity, tamper detection, derived facts, and the helper codecs."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from src.stacks import abi
from src.stacks.clihelp import normalize_oclif_manifest, parse_cobra_help, parse_commander_help
from src.stacks.keccak import keccak256, selector
from src.stacks.registry import STACKS_DIR, Stack, StackError, default_stack, load_stacks

CUR, LEG, OLD = "cli-2.0.0-alpha.43", "cli-1.5", "cli-2.0.0-alpha.42"


def test_all_stacks_load_and_verify() -> None:
    stacks = load_stacks()
    assert set(stacks) == {CUR, LEG, OLD}
    assert default_stack().id == CUR
    assert stacks[LEG].status == "legacy" and stacks[CUR].status == "supported" and stacks[OLD].status == "unsupported"


@pytest.fixture
def stack_copy(tmp_path) -> Path:
    dst = tmp_path / CUR
    shutil.copytree(STACKS_DIR / CUR, dst)
    return dst


def test_tampered_upstream_file_is_rejected(stack_copy: Path) -> None:
    f = stack_copy / "upstream" / "contracts" / "abi" / "InputBox.json"
    f.write_text(f.read_text().replace("addInput", "addlnput"))
    with pytest.raises(StackError, match="does not match lock.json"):
        Stack(stack_copy).verify()


def test_unlisted_upstream_file_is_rejected(stack_copy: Path) -> None:
    (stack_copy / "upstream" / "extra.json").write_text("{}")
    with pytest.raises(StackError, match="not in lock.json"):
        Stack(stack_copy).verify()


def test_changed_upstream_section_needs_a_resync(stack_copy: Path) -> None:
    m = stack_copy / "manifest.yaml"
    m.write_text(m.read_text().replace("tag: v2.0.0-alpha.14, path: internal/jsonrpc", "tag: v2.0.0-alpha.15, path: internal/jsonrpc"))
    with pytest.raises(StackError, match="changed since the last sync"):
        Stack(stack_copy).verify()


def test_unknown_manifest_key_is_rejected(stack_copy: Path) -> None:
    m = stack_copy / "manifest.yaml"
    m.write_text(m.read_text().replace("generation: v2", "generation: v2\nmystery_key: 1"))
    with pytest.raises(StackError, match="manifest.yaml is invalid"):
        Stack(stack_copy)


def test_reference_to_a_missing_function_is_rejected(stack_copy: Path) -> None:
    m = stack_copy / "manifest.yaml"
    m.write_text(m.read_text().replace("function: depositErc20Tokens", "function: depositERC20Tokens"))
    with pytest.raises(StackError, match="portal erc20"):
        Stack(stack_copy).verify()


def test_removed_functions_are_absent_from_the_abis() -> None:
    s = load_stacks()[CUR]
    for r in s.manifest.contracts.removed_functions:
        assert not s.has_signature(r.contract, r.signature)
        assert selector(r.signature) == r.selector


def test_lock_matches_disk() -> None:
    import hashlib

    for s in load_stacks().values():
        for rel, digest in s.lock.files.items():
            assert hashlib.sha256((s.dir / rel).read_bytes()).hexdigest() == digest


def test_appendix_a_selectors() -> None:
    s = load_stacks()[CUR]
    expected = {
        ("InputBox", "addInput"): "0x1789cd63",
        ("EtherPortal", "depositEther"): "0x938c054f",
        ("Erc20Portal", "depositErc20Tokens"): "0x766afa3a",
        ("Erc721Portal", "depositErc721Token"): "0xb1b387e2",
        ("Erc1155SinglePortal", "depositSingleErc1155Token"): "0xde84900a",
        ("Erc1155BatchPortal", "depositBatchErc1155Token"): "0x08c89e72",
        ("IApplication", "executeOutput"): "0x33137b76",
        ("Outputs", "Voucher"): "0x237a816f",
        ("Outputs", "Notice"): "0xc258d6e5",
        ("Outputs", "DelegateCallVoucher"): "0x10321e8b",
        ("ApplicationFactory", "newApplication(address,address,bytes32,address,(address,uint8,uint8,uint64,address))"): "0x0e116170",
        ("AuthorityFactory", "newAuthority(address,uint256,uint256)"): "0x6dbc5ab0",
        ("QuorumFactory", "newQuorum(address[],uint256,uint256)"): "0xae123219",
    }
    for (contract, fn), sel in expected.items():
        assert s.selector(contract, fn) == sel, (contract, fn)
    assert load_stacks()[LEG].selector("CartesiDApp", "executeVoucher") == "0x1250482f"


def test_onchain_facts() -> None:
    cur, leg = load_stacks()[CUR], load_stacks()[LEG]
    for chain in (1, 10, 8453, 42161):
        assert cur.address("InputBox", chain) is None, f"alpha.10 InputBox must not be offered on mainnet {chain}"
        assert cur.listed_address("InputBox", chain) is not None
        assert leg.address("InputBox", chain) is not None  # v1.4 is deployed on the mainnets
    for chain in (11155111, 11155420, 84532, 421614, 31337):
        assert cur.address("InputBox", chain) is not None
    assert cur.address("DaveAppFactory", 31337) != cur.address("DaveAppFactory", 11155111)


def test_cli_trees() -> None:
    cur, leg = load_stacks()[CUR], load_stacks()[LEG]
    assert {"create", "build", "run", "send", "deposit erc20", "withdraw", "refund", "foreclose"} <= set(cur.command_paths())
    epoch, template = cur.option("run", "--epoch-length"), cur.option("create", "--template")
    assert epoch is not None and epoch["default"] == "720"
    assert template is not None and template["choices"]
    assert {"send erc20", "send generic", "deploy"} <= set(leg.command_paths())
    assert cur.node_option("deploy application", "--prt") is not None
    refund = cur.node_command("refund")
    assert refund is not None and refund["arguments"][1]["name"] == "input-index"


# --- keccak / abi / help parsers -----------------------------------------------------------


def test_keccak_vectors() -> None:
    assert keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert keccak256(b"abc").hex() == "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"
    assert keccak256(b"a" * 200).hex() == "96ea54061def936c4be90b518992fdc6f12f535068a256229aca54267b4d084d"  # two blocks
    assert selector("transfer(address,uint256)") == "0xa9059cbb"


def test_selectors_agree_with_forge_method_identifiers() -> None:
    """Every function of every ABI: our keccak == the method_identifiers recorded at sync (checked against forge there)."""
    for s in load_stacks().values():
        for rel in s.lock.files:
            if "/abi/" in rel:
                d = json.loads((s.dir / rel).read_text())
                for item in d["abi"]:
                    if item.get("type") == "function":
                        assert d["method_identifiers"][abi.signature(item)] == abi.selector_of(item)


def test_checksum_address() -> None:
    assert abi.checksum_address("0x5aaeb6053f3e94c9b9a09f33669435e7ef1beaed") == "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"


ABI_VECTORS = [
    ("address,uint256,bytes", ["0x3332DE61a8BB9aC84893b2f552Fe81C9a6dC5419", 12345, "0xdeadbeef"]),
    ("uint256[],uint256[],bytes,bytes", [[1, 2], [3, 4], "0x", "0x01"]),
    ("(uint64,bytes32[])", [[5, ["0x" + "11" * 32, "0x" + "22" * 32]]]),
    ("string,bool,int8", ["hello", True, -5]),
    ("bytes32,address[2]", ["0x" + "ab" * 32, ["0x" + "01" * 20, "0x" + "02" * 20]]),
    ("(address,uint8,uint8,uint64,address)", [["0x" + "01" * 20, 5, 10, 7, "0x" + "02" * 20]]),
]


@pytest.mark.parametrize("types, values", ABI_VECTORS)
def test_abi_round_trip(types: str, values: list) -> None:
    enc = abi.encode(types, values)
    dec = abi.decode(types, enc)
    assert abi.encode(types, dec) == enc


@pytest.mark.skipif(shutil.which("cast") is None, reason="cast not installed")
@pytest.mark.parametrize("types, values", ABI_VECTORS)
def test_abi_matches_cast(types: str, values: list) -> None:
    def arg(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, list):
            return "(" + ",".join(arg(x) for x in v) + ")" if types.startswith("(") else "[" + ",".join(arg(x) for x in v) + "]"
        return str(v)

    args = [arg(v) for v in values]
    if types.startswith("("):  # nested tuple with an inner array
        inner = values[0]
        args = ["(" + ",".join("[" + ",".join(x) + "]" if isinstance(x, list) else arg(x) for x in inner) + ")"]
    out = subprocess.run(["cast", "abi-encode", f"f({types})", *args], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "0x" + abi.encode(types, values).hex()


def test_abi_rejects_bad_values() -> None:
    for types, values in [("uint8", [256]), ("address", ["0x12"]), ("bytes2", ["0x01"]), ("bool", ["yes"]), ("uint256", [-1])]:
        with pytest.raises(abi.AbiError):
            abi.encode(types, values)
    with pytest.raises(abi.AbiError):
        abi.decode("bytes", b"\x00" * 31)


def test_packed_encoding() -> None:
    out = abi.encode_packed("address,uint256,bytes,uint16[]", ["0x" + "01" * 20, 1, "0xff", [1, 2]])
    assert out.hex() == "01" * 20 + (1).to_bytes(32, "big").hex() + "ff" + (1).to_bytes(32, "big").hex() + (2).to_bytes(32, "big").hex()


COMMANDER = """Usage: cartesi run [options]

Run a local cartesi node for the application.

Options:
  --block-time <number>            interval between blocks (in seconds)
                                   (default: 2)
  --default-block <string>         default block (choices: "latest", "safe",
                                   "finalized", default: "latest")
  -p, --port <number>              port to listen on
  -h, --help                       display help for command

Signs as somebody. Extra text:
  FOO=1 cartesi run
"""

COBRA = """Withdraw funds

Usage:
  cli withdraw [app-name-or-address] [flags]

Examples:
cli withdraw echo --proof-file p.json

Flags:
  -h, --help                 help for withdraw
      --proof-file string    proof file
      --wait-timeout duration   wait (default 2m0s)
  -y, --yes                  skip

Global Flags:
      --epoch-length uint   Epoch length (default 10)

Supported Environment Variables:
  CARTESI_AUTH_MNEMONIC, CARTESI_AUTH_PRIVATE_KEY  signer
"""


def test_commander_parser() -> None:
    d = parse_commander_help(COMMANDER)
    opts = {o["long"]: o for o in d["options"]}
    assert opts["--block-time"]["default"] == "2"
    assert opts["--default-block"]["choices"] == ["latest", "safe", "finalized"] and opts["--default-block"]["default"] == "latest"
    assert opts["--port"]["short"] == "-p"
    assert all(o["long"] for o in d["options"])  # the trailing text is not an option
    assert "FOO=1" in d["epilog"]


def test_cobra_parser() -> None:
    d = parse_cobra_help(COBRA)
    assert d["arguments"] == [{"name": "app-name-or-address", "required": False, "variadic": False}]
    opts = {o["long"]: o for o in d["options"]}
    assert opts["--proof-file"]["takes_value"] and opts["--yes"]["short"] == "-y" and not opts["--yes"]["takes_value"]
    assert opts["--wait-timeout"]["default"] == "2m0s"
    assert d["global_options"][0]["default"] == "10"
    assert [e["name"] for e in d["environment"]] == ["CARTESI_AUTH_MNEMONIC", "CARTESI_AUTH_PRIVATE_KEY"]


def test_oclif_normalizer() -> None:
    tree = normalize_oclif_manifest(
        {"commands": {"send": {"flags": {}}, "send:erc20": {"description": "d", "flags": {"amount": {"type": "option"}, "yes": {"type": "boolean", "char": "y"}}}}}
    )
    assert tree["send"]["subcommands"][0]["name"] == "erc20"
    opts = {o["long"]: o for o in tree["send erc20"]["options"]}
    assert opts["--amount"]["takes_value"] and opts["--yes"]["short"] == "-y"


def test_manifest_files_are_plain_yaml() -> None:
    for d in STACKS_DIR.iterdir():
        if (d / "manifest.yaml").exists():
            data = yaml.safe_load((d / "manifest.yaml").read_text())
            assert data["id"] == d.name


def test_decoder_is_bounded_against_shared_offset_bombs() -> None:
    def word(x: int) -> bytes:
        return x.to_bytes(32, "big")

    n = 200  # ~19 KB that would decode to n**3 values without a budget
    outer = word(n) + word(32 * n) * n
    middle = word(n) + word(32 * n) * n
    inner = word(n) + word(7) * n
    with pytest.raises(abi.AbiError, match="more than"):
        abi.decode("uint256[][][]", word(32) + outer + middle + inner)
    with pytest.raises(abi.AbiError, match="larger than"):
        abi.decode("uint256[10000000]", b"")
    with pytest.raises(abi.AbiError, match="deeper"):
        abi.normalize_type("uint256" + "[]" * 12)


def test_semver_ordering_for_the_default_stack() -> None:
    from src.stacks.registry import _version_key

    class V:
        def __init__(self, v: str) -> None:
            self.cli_version = v

    order = ["1.5.0", "2.0.0-alpha.9", "2.0.0-alpha.43", "2.0.0-beta.1", "2.0.0-beta.2", "2.0.0-rc.1", "2.0.0"]
    assert sorted(reversed(order), key=lambda v: _version_key(V(v))) == order  # type: ignore[arg-type]


def test_upgrade_to_must_name_a_supported_stack(tmp_path, monkeypatch) -> None:
    import src.stacks.registry as reg

    for sid in (CUR, LEG, OLD):
        shutil.copytree(STACKS_DIR / sid, tmp_path / sid)
    m = tmp_path / LEG / "manifest.yaml"
    m.write_text(m.read_text().replace("generation: v1", f"generation: v1\nupgrade_to: {OLD}"))
    monkeypatch.setattr(reg, "STACKS_DIR", tmp_path)
    reg.load_stacks.cache_clear()
    try:
        with pytest.raises(StackError, match="upgrade_to"):
            reg.load_stacks()
    finally:
        reg.load_stacks.cache_clear()
