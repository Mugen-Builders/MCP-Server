"""Turn a CLI's own help into a normalised command tree (`upstream/cli/commands.json`).

Two upstream shapes are supported:
- commander `--help` text (CLI 2.0 alphas), parsed here;
- an oclif `oclif.manifest.json` (CLI 1.x), which already is a machine-readable tree.

Both normalise to the same JSON so tools can validate flags without caring which CLI generation they target.
"""

from __future__ import annotations

import re
from typing import Any

_SECTION = re.compile(r"^(Usage|Arguments|Options|Global Options|Commands):\s*(.*)$")
_ENTRY = re.compile(r"^  (\S.*?)(?:\s{2,}(\S.*))?$")
_TRAILER = re.compile(r"\s*\(((?:choices|default|env|preset): .*)\)\s*$")


def _parse_trailer(desc: str) -> tuple[str, dict[str, Any]]:
    """Split `text (choices: "a", "b", default: "x")` into text and {choices, default}."""
    m = _TRAILER.search(desc)
    if not m:
        return desc.strip(), {}
    inner = m.group(1)
    meta: dict[str, Any] = {}
    # split on ", <key>: " boundaries while keeping quoted choice lists intact
    parts = re.split(r",\s*(?=(?:choices|default|env|preset): )", inner)
    for part in parts:
        key, _, value = part.partition(": ")
        value = value.strip()
        if key == "choices":
            meta["choices"] = re.findall(r'"([^"]*)"', value) or [v.strip() for v in value.split(",")]
        else:
            meta[key] = value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value
    return desc[: m.start()].strip(), meta


def _parse_option(term: str, desc: str) -> dict[str, Any]:
    flags = term.strip()
    short = long = None
    value = None
    for token in re.split(r",\s*|\s+", flags):
        if token.startswith("--"):
            long = token
        elif token.startswith("-") and len(token) == 2:
            short = token
        elif token.startswith(("<", "[")):
            value = token
    text, meta = _parse_trailer(desc)
    return {
        "flags": flags,
        "long": long,
        "short": short,
        "value": value,
        "takes_value": value is not None,
        "value_required": bool(value and value.startswith("<")),
        "description": text,
        "default": meta.get("default"),
        "choices": meta.get("choices"),
    }


def _parse_argument(term: str, desc: str) -> dict[str, Any]:
    text, meta = _parse_trailer(desc)
    return {"name": term.strip(), "description": text, "default": meta.get("default"), "choices": meta.get("choices")}


def _usage_arguments(usage: str) -> list[dict[str, Any]]:
    """`cartesi send [options] [input]` -> [{name: input, required: False, variadic: False}]."""
    out = []
    for m in re.finditer(r"([<\[])([^>\]]+)([>\]])", usage):
        name = m.group(2)
        if name in ("options", "command"):
            continue
        out.append({"name": name.rstrip("."), "required": m.group(1) == "<", "variadic": name.endswith("...")})
    return out


def parse_commander_help(text: str) -> dict[str, Any]:
    """Parse one `cartesi <command> --help` page."""
    lines = text.splitlines()
    section = None
    usage = ""
    description: list[str] = []
    entries: dict[str, list[tuple[str, str]]] = {"Arguments": [], "Options": [], "Global Options": [], "Commands": []}
    epilog: list[str] = []
    for raw in lines:
        line = raw.rstrip()
        m = _SECTION.match(line)
        if m:
            section = m.group(1)
            if section == "Usage":
                usage = m.group(2).strip()
            continue
        if section == "Usage":
            if line.strip():
                description.append(line.strip())
            continue
        if section == "Epilog":
            epilog.append(line)
            continue
        if section in entries:
            if not line.strip():
                continue
            if not line.startswith(" "):
                section = "Epilog"  # text added after the option list (commander addHelpText)
                epilog.append(line)
                continue
            em = _ENTRY.match(line)
            if em and not line.startswith("   "):
                entries[section].append((em.group(1), em.group(2) or ""))
            elif entries[section]:
                term, desc = entries[section][-1]
                entries[section][-1] = (term, f"{desc} {line.strip()}".strip())
    arg_desc = {a["name"]: a for a in (_parse_argument(t, d) for t, d in entries["Arguments"])}
    arguments = []
    for a in _usage_arguments(usage):
        extra = arg_desc.get(a["name"], {})
        arguments.append({**a, "description": extra.get("description"), "default": extra.get("default"), "choices": extra.get("choices")})
    subcommands = []
    for term, desc in entries["Commands"]:
        name = term.split()[0]
        if name != "help":
            subcommands.append({"name": name, "usage": term, "description": desc.strip()})
    return {
        "usage": usage,
        "description": " ".join(description),
        "arguments": arguments,
        "options": [_parse_option(t, d) for t, d in entries["Options"]],
        "global_options": [_parse_option(t, d) for t, d in entries["Global Options"]],
        "subcommands": subcommands,
        "epilog": "\n".join(epilog).strip(),
    }


_COBRA_SECTION = re.compile(
    r"^(Usage|Aliases|Examples|Available Commands|Flags|Global Flags|Supported Environment Variables|Additional help topics):\s*$"
)
_COBRA_FLAG = re.compile(r"^\s+(?:(-\w), )?(--[\w-]+)(?: (\w+))?\s{2,}(.*)$")
_COBRA_DEFAULT = re.compile(r'\s*\(default (?:"([^"]*)"|([^)]*))\)\s*$')


def parse_cobra_help(text: str) -> dict[str, Any]:
    """Parse one `<go-cli> <command> --help` page (spf13/cobra layout)."""
    section = None
    description: list[str] = []
    usage: list[str] = []
    examples: list[str] = []
    commands: list[dict[str, str]] = []
    flags: dict[str, list[dict[str, Any]]] = {"Flags": [], "Global Flags": []}
    env: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        m = _COBRA_SECTION.match(line)
        if m:
            section = m.group(1)
            continue
        if section is None:
            if line.strip():
                description.append(line.strip())
        elif section == "Usage":
            if line.strip():
                usage.append(line.strip())
        elif section == "Examples":
            examples.append(line)
        elif section == "Available Commands":
            if line.strip():
                name, _, desc = line.strip().partition(" ")
                if name not in ("help", "completion"):
                    commands.append({"name": name, "usage": name, "description": desc.strip()})
        elif section in flags:
            fm = _COBRA_FLAG.match(line)
            if fm:
                short, long, vtype, desc = fm.groups()
                dm = _COBRA_DEFAULT.search(desc)
                default = None
                if dm:
                    default = dm.group(1) if dm.group(1) is not None else dm.group(2)
                    desc = desc[: dm.start()]
                takes_value = vtype is not None
                flags[section].append(
                    {
                        "flags": ", ".join(x for x in (short, long) if x) + (f" {vtype}" if vtype else ""),
                        "long": long,
                        "short": short,
                        "value": f"<{vtype}>" if vtype else None,
                        "takes_value": takes_value,
                        "value_required": takes_value,
                        "value_type": vtype or "bool",
                        "description": desc.strip(),
                        "default": default,
                        "choices": None,
                    }
                )
        elif section == "Supported Environment Variables":
            if line.strip():
                parts = re.split(r"\s{2,}", line.strip(), maxsplit=1)
                names, desc = parts[0], (parts[1] if len(parts) > 1 else "")
                for name in (n.strip() for n in names.split(",")):
                    if name:
                        env.append({"name": name, "description": desc.strip()})
    main_usage = next((u for u in usage if not u.endswith("[command]")), usage[0] if usage else "")
    return {
        "usage": main_usage,
        "description": " ".join(description),
        "arguments": _usage_arguments(main_usage.replace("[flags]", "")),
        "options": flags["Flags"],
        "global_options": flags["Global Flags"],
        "subcommands": commands,
        "environment": env,
        "examples": "\n".join(examples).strip(),
    }


def normalize_oclif_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """oclif.manifest.json -> {command path: entry} in the same shape as parse_commander_help."""
    commands: dict[str, Any] = {}
    for cid, c in sorted(manifest.get("commands", {}).items()):
        path = cid.replace(":", " ")
        options = []
        for name, f in c.get("flags", {}).items():
            takes_value = f.get("type") == "option"
            long = f"--{name}"
            short = f"-{f['char']}" if f.get("char") else None
            flags = ", ".join(x for x in (short, long + ("=<value>" if takes_value else "")) if x)
            options.append(
                {
                    "flags": flags,
                    "long": long,
                    "short": short,
                    "value": "<value>" if takes_value else None,
                    "takes_value": takes_value,
                    "value_required": takes_value,
                    "description": (f.get("summary") or f.get("description") or "").strip(),
                    "default": None if f.get("default") is None else str(f.get("default")),
                    "choices": f.get("options"),
                    "env": f.get("env"),
                    "group": f.get("helpGroup"),
                }
            )
        args = [
            {
                "name": name,
                "required": bool(a.get("required")),
                "variadic": False,
                "description": a.get("description"),
                "default": a.get("default"),
                "choices": a.get("options"),
            }
            for name, a in c.get("args", {}).items()
        ]
        commands[path] = {
            "usage": f"cartesi {path}",
            "description": (c.get("summary") or c.get("description") or "").strip(),
            "arguments": args,
            "options": options,
            "global_options": [],
            "subcommands": [],
        }
    for path in list(commands):
        parent, _, child = path.rpartition(" ")
        if parent and parent in commands:
            commands[parent]["subcommands"].append(
                {"name": child, "usage": child, "description": commands[path]["description"]}
            )
    return commands
