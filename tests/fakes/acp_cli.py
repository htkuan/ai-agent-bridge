"""Scripted ACP peer running over real stdio."""

from __future__ import annotations

import json
import sys
from typing import Any


def send(**fields: Any) -> None:
    print(json.dumps({"jsonrpc": "2.0", **fields}), flush=True)


def update(**fields: Any) -> None:
    send(method="session/update", params={"sessionId": "native", "update": fields})


def message(text: str) -> None:
    update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": text})


def check_permission() -> None:
    update(sessionUpdate="tool_call", toolCallId="1", title="Read")
    send(
        id=99,
        method="session/request_permission",
        params={
            "sessionId": "native",
            "toolCall": {"toolCallId": "1"},
            "options": [],
        },
    )
    answer = json.loads(sys.stdin.readline())
    if answer["result"]["outcome"]["outcome"] != "cancelled":
        raise RuntimeError("expected denial")


def main(mode: str, reply: str) -> None:
    caps: dict[str, object] = {"loadSession": mode != "single"}
    if mode == "resume":
        caps["sessionCapabilities"] = {"resume": {}}
    for line in sys.stdin:
        req = json.loads(line)
        method = req.get("method")
        ident = req.get("id")
        params = req.get("params", {})
        match method:
            case "initialize":
                send(id=ident, result={"protocolVersion": 1, "agentCapabilities": caps})
            case "session/new":
                send(id=ident, result={"sessionId": "native"})
            case "session/load" | "session/resume":
                if method == "session/load":
                    message("old")
                send(id=ident, result={})
                reply = method + " " + params["sessionId"]
            case "session/prompt":
                if mode == "error":
                    send(id=ident, error={"code": -32603, "message": "boom"})
                    continue
                if mode == "hang":
                    continue
                check_permission()
                message(params["prompt"][0]["text"] if mode == "echo" else reply)
                send(id=ident, result={"stopReason": "end_turn"})
            case _:
                return


if __name__ == "__main__":
    main(*sys.argv[1:])
