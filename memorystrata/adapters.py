"""Serialize an already checked, normal project stdio invocation."""
import json

from .wire import require


def _json(entry):
    return {"mcpServers": {"memorystrata": entry}}


def codex_table(entry):
    # Preserve the original TOML layout and Windows/Unicode argument quoting.
    return ("[mcp_servers.memorystrata]\ncommand = "+json.dumps(entry["command"], ensure_ascii=False)
            +"\nargs = "+json.dumps(entry["args"], ensure_ascii=False)+"\n")


def _literal(entry):
    # Do not hand a path already checked by the CLI to a host as a variable.
    require(all("${" not in arg for arg in (entry["command"], *entry["args"])),
            "host setup requires literal paths and arguments")
    return entry


def _claude_code(entry):
    return _json({"type": "stdio", **_literal(entry)})


def _antigravity(entry):
    return _json(_literal(entry))


RENDERERS = {
    "json": _json,
    "codex": codex_table,
    "claude-code": _claude_code,
    "antigravity": _antigravity,
}


def render(kind, entry):
    return RENDERERS[kind](entry)
