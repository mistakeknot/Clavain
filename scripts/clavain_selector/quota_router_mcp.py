"""Bounded synchronous stdio adapter. No owner tools and no network listener."""

import sys

from .quota_io import FRAME, dumps, loads, require
from .quota_picker import LABS, ROLES
from .quota_router import respond

TOOLS = {
    "route_switch_check": {"threadId": {"type": "string", "minLength": 1}},
    "route_pick": {
        "role": {"type": "string", "enum": sorted(ROLES)},
        "excludeLab": {"type": "string", "enum": sorted(LABS)},
        "claudeOnly": {"type": "boolean"},
        "exclude_lab": {"type": "string", "enum": sorted(LABS)},
        "claude_only": {"type": "boolean"},
    },
}
VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")


def handle(msg, context=None):
    response = {"jsonrpc": "2.0", "id": None}
    try:
        require(msg["jsonrpc"] == "2.0" and type(msg["method"]) is str)
        if "id" not in msg:
            return None
        require(type(msg["id"]) in (int, str))
        response["id"] = msg["id"]
        method = msg["method"]
        params = msg.get("params", {})
        if method == "initialize":
            version = params["protocolVersion"]
            result = {
                "protocolVersion": version if version in VERSIONS else VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "clavain-quota-router", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": name,
                        "inputSchema": {
                            "type": "object",
                            "properties": props,
                            "required": [next(iter(props))],
                            "additionalProperties": False,
                        },
                    }
                    for name, props in TOOLS.items()
                ]
            }
        elif method == "tools/call":
            require(
                params["name"] in TOOLS
                and set(params) <= {"name", "arguments", "_meta"}
            )
            value = respond(params["name"], params["arguments"], context)
            result = {
                "content": [{"type": "text", "text": dumps(value).decode()}],
                "isError": value["status"] == "hold",
            }
        elif method == "ping":
            result = {}
        else:
            return response | {"error": {"code": -32601, "message": "Method not found"}}
        return response | {"result": result}
    except Exception:  # noqa: BLE001 - never expose host diagnostics
        return response | {"error": {"code": -32602, "message": "Invalid request"}}


def main():
    stream = sys.stdin.buffer
    while line := stream.readline(FRAME + 1):
        try:
            if len(line) > FRAME:
                while line and not line.endswith(b"\n"):
                    line = stream.readline(FRAME + 1)
                raise ValueError
            response = handle(loads(line))
        except Exception:  # noqa: BLE001 - never expose host diagnostics
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        if response is not None:
            print(dumps(response).decode(), flush=True)


if __name__ == "__main__":
    main()
