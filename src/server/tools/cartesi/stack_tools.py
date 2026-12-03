"""detect_cartesi_stack: map what the user has (CLI version, Dockerfile, cartesi.toml, package.json) to a stack."""

from __future__ import annotations

import json
import re
import tomllib

from pydantic import BaseModel, Field

from src.server.tools._envelope import READ_ONLY
from src.server.tools.cartesi._common import (
    InvalidInput,
    Support,
    guarded,
    match_cli_version,
    parse_version,
    unsupported_help,
    version_string,
)
from src.stacks.registry import Stack, default_stack, load_stacks


class Evidence(BaseModel):
    source: str
    found: str
    stack: str | None
    detail: str


class StackDetection(BaseModel):
    stack: str | None = Field(description="Matched stack id, or null when unsupported or unknown.")
    support: Support | None
    summary: str
    evidence: list[Evidence]
    conflicts: list[str] = Field(default_factory=list)
    install: str | None = None
    upgrade_steps: list[str] = Field(default_factory=list)
    components: dict[str, dict[str, str]] = Field(default_factory=dict)
    supported_stacks: list[dict[str, str]]


def _stacks() -> list[Stack]:
    """Stacks this server serves (unsupported ones are never a match), the default first."""
    default = default_stack()
    served = [s for s in load_stacks().values() if s.status != "unsupported"]
    return sorted(served, key=lambda s: s.id != default.id)


def _from_cli(text: str) -> Evidence:
    stack, why = match_cli_version(text)
    v = parse_version(text)
    return Evidence(source="cli_version", found=version_string(v) if v else text.strip()[:80], stack=stack.id if stack else None, detail=why)


def _from_dockerfile(text: str) -> list[Evidence]:
    out = []
    for s in _stacks():
        d = s.manifest.detect
        for arg, versions in d.dockerfile_args.items():
            for m in re.finditer(rf"\bARG\s+{re.escape(arg)}\s*=\s*([^\s#]+)", text):
                found = m.group(1).strip("\"'")
                if found in versions:
                    out.append(Evidence(source="dockerfile", found=f"{arg}={found}", stack=s.id, detail=f"{arg}={found} is the template pin of {s.id}"))
                elif arg == d.family_dockerfile_arg:
                    out.append(
                        Evidence(
                            source="dockerfile",
                            found=f"{arg}={found}",
                            stack=None,
                            detail=f"{arg} marks the {s.generation} generation, but {found} is not this server's pin ({', '.join(versions)}): an unsupported release of that line",
                        )
                    )
    # de-duplicate (the same ARG can appear in both stacks' families only once per match)
    seen, unique = set(), []
    for e in out:
        if (e.found, e.stack) not in seen:
            seen.add((e.found, e.stack))
            unique.append(e)
    return unique


def _from_toml(text: str) -> list[Evidence]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise InvalidInput(f"cartesi_toml is not valid TOML: {exc}") from exc
    out = []
    sdk = data.get("sdk")
    if isinstance(sdk, str):
        hit = next((s for s in _stacks() if sdk in s.manifest.detect.sdk_images), None)
        out.append(
            Evidence(
                source="cartesi.toml",
                found=f"sdk = {sdk}",
                stack=hit.id if hit else None,
                detail=f"SDK image of {hit.id}" if hit else "this SDK image belongs to no supported stack",
            )
        )
    keys = sorted(data)
    for s in _stacks():
        allowed = s.manifest.cli.config_keys
        if allowed and keys and all(k in allowed for k in keys) and any(k in ("prt", "withdrawal", "nvrams") for k in keys):
            out.append(Evidence(source="cartesi.toml", found=f"top-level keys {keys}", stack=s.id, detail=f"keys only {s.id} accepts"))
        elif allowed and keys and any(k not in allowed for k in keys):
            bad = [k for k in keys if k not in allowed]
            out.append(Evidence(source="cartesi.toml", found=f"top-level keys {keys}", stack=None, detail=f"{s.id} rejects unknown keys {bad}"))
    return out


def _from_package_json(text: str) -> list[Evidence]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidInput(f"package_json is not valid JSON: {exc}") from exc
    out = []
    for section in ("dependencies", "devDependencies"):
        ver = (data.get(section) or {}).get("@cartesi/cli")
        if isinstance(ver, str):
            e = _from_cli(ver)
            out.append(Evidence(source=f"package.json {section}", found=f"@cartesi/cli {ver}", stack=e.stack, detail=e.detail))
    return out


async def detect_cartesi_stack(
    cli_version: str = "",
    dockerfile: str = "",
    cartesi_toml: str = "",
    package_json: str = "",
) -> StackDetection:
    """Identify which Cartesi stack a project uses, whether this server supports it, and how to upgrade.

    Pass any of: the output of `cartesi --version` (cli_version), the project's Dockerfile content, its
    cartesi.toml content, or its package.json content. The CLI version is the most reliable signal.
    Returns the stack id to pass as `stack` to the other Cartesi tools.
    """
    for name, value, cap in (("dockerfile", dockerfile, 200_000), ("cartesi_toml", cartesi_toml, 100_000), ("package_json", package_json, 200_000)):
        if len(value) > cap:
            raise InvalidInput(f"{name} is longer than {cap} characters; pass only the file content.")
    if not any((cli_version, dockerfile, cartesi_toml, package_json)):
        raise InvalidInput(
            "Pass at least one of cli_version, dockerfile, cartesi_toml or package_json.",
            next_steps=["Run `cartesi --version` in the project and pass its output as cli_version."],
        )
    evidence: list[Evidence] = []
    if cli_version:
        evidence.append(_from_cli(cli_version))
    if dockerfile:
        evidence.extend(_from_dockerfile(dockerfile))
    if cartesi_toml:
        evidence.extend(_from_toml(cartesi_toml))
    if package_json:
        evidence.extend(_from_package_json(package_json))

    matched = [e.stack for e in evidence if e.stack]
    unsupported_signals = [e for e in evidence if e.stack is None]
    primary = next((e for e in evidence if e.source == "cli_version"), None)
    chosen: str | None
    if primary is not None:
        chosen = primary.stack
    else:
        chosen = matched[0] if matched else None
    conflicts = sorted({m for m in matched if m != chosen})
    conflict_notes = [f"Other evidence points at {c}: the CLI and the project files disagree." for c in conflicts]

    target = default_stack()
    supported = [{"id": s.id, "status": s.status, "title": s.manifest.title} for s in _stacks()]
    if chosen:
        s = load_stacks()[chosen]
        upgrade = []
        if s.status == "legacy":
            _, upgrade = unsupported_help()
            upgrade = [f"{s.id} is legacy: it still works, but plan the move to {target.id}.", *upgrade]
        return StackDetection(
            stack=s.id,
            support=s.status,
            summary=f"{s.manifest.title}: {s.status}. Pass stack='{s.id}' to the other Cartesi tools.",
            evidence=evidence,
            conflicts=conflict_notes,
            install=s.manifest.cli.install,
            upgrade_steps=upgrade,
            components=s.manifest.components,
            supported_stacks=supported,
        )
    found = next((e.found for e in unsupported_signals), None)
    msg, steps = unsupported_help(found)
    return StackDetection(
        stack=None,
        support="unsupported" if unsupported_signals else None,
        summary=msg if unsupported_signals else "No stack could be identified from what was given.",
        evidence=evidence,
        conflicts=conflict_notes,
        install=target.manifest.cli.install,
        upgrade_steps=steps,
        components=target.manifest.components,
        supported_stacks=supported,
    )


def register(server) -> None:
    server.add_tool(guarded(detect_cartesi_stack), name="detect_cartesi_stack", annotations=READ_ONLY)
