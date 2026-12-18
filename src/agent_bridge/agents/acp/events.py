from __future__ import annotations

import asyncio
from typing import Any, Never

from acp import Agent, Client, RequestError
from acp.schema import (
    AgentMessageChunk,
    DeniedOutcome,
    RequestPermissionResponse,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
)

from agent_bridge.bridge.events import BridgeEvent, StatusUpdate, TextDelta


class TurnClient(Client):
    def __init__(self) -> None:
        self.events = asyncio.Queue[BridgeEvent]()
        self.active_session: str | None = None
        self.chunks: list[str] = []

    async def request_permission(
        self, session_id: str, tool_call: object, options: object, **kwargs: Any
    ) -> RequestPermissionResponse:
        return RequestPermissionResponse(outcome=DeniedOutcome())

    async def session_update(
        self, session_id: str, update: object, **kwargs: Any
    ) -> None:
        # Loading a session replays old messages before the prompt starts.
        if session_id != self.active_session:
            return
        match update:
            case AgentMessageChunk(content=TextContentBlock(text=text)):
                self.chunks.append(text)
                self.events.put_nowait(TextDelta(text))
            case ToolCallStart() | ToolCallProgress():
                self.events.put_nowait(
                    StatusUpdate(update.title or "Tool", update.status or "")
                )
            case _:
                pass

    def on_connect(self, conn: Agent) -> None:
        pass

    async def _unsupported(self, *args: object, **kwargs: object) -> Never:
        raise RequestError.method_not_found("Unsupported ACP client capability")

    # No filesystem, terminal, MCP or interactive capabilities advertised.
    write_text_file = read_text_file = _unsupported
    create_terminal = terminal_output = release_terminal = _unsupported
    wait_for_terminal_exit = kill_terminal = _unsupported
    create_elicitation = mcp_message = ext_method = _unsupported

    async def _ignore(self, *args: object, **kwargs: object) -> None:
        pass

    complete_elicitation = auth_status_update = ext_notification = _ignore
