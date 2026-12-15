from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import suppress

from acp import PROTOCOL_VERSION, spawn_agent_process
from acp.client import ClientSideConnection
from acp.schema import TextContentBlock

from agent_bridge.agents.acp.config import AcpConfig
from agent_bridge.agents.acp.events import TurnClient
from agent_bridge.agents.handles import SessionHandleStore
from agent_bridge.bridge.events import BridgeEvent, Completion

logger = logging.getLogger(__name__)


class AcpController:
    def __init__(self, config: AcpConfig) -> None:
        self._config = config
        self._handles = SessionHandleStore(
            config.work_dir / ".agent-bridge" / "acp-sessions.json"
        )

    async def cleanup_session(self, session_id: str) -> None:
        self._handles.discard(session_id)

    cleanup_ephemeral = cleanup_session

    async def _open(
        self, agent: ClientSideConnection, session_id: str, is_new: bool
    ) -> str:
        init = await agent.initialize(protocol_version=PROTOCOL_VERSION)
        if init.protocol_version != PROTOCOL_VERSION:
            raise ValueError("Incompatible ACP protocol version")
        cwd = str(self._config.work_dir.resolve())
        handle = None if is_new else self._handles.get(session_id)
        if handle is None:
            session = await agent.new_session(cwd=cwd, mcp_servers=[])
            self._handles.put(session_id, session.session_id)
            return session.session_id
        caps = init.agent_capabilities
        if (
            caps
            and caps.session_capabilities
            and caps.session_capabilities.resume is not None
        ):
            await agent.resume_session(session_id=handle, cwd=cwd, mcp_servers=[])
        elif caps and caps.load_session:
            await agent.load_session(session_id=handle, cwd=cwd, mcp_servers=[])
        else:
            raise ValueError(
                "ACP agent supports single turns only. Start a new conversation."
            )
        return handle

    async def _prompt(
        self, client: TurnClient, session_id: str, is_new: bool, prompt: str
    ) -> Completion:
        config = self._config
        async with spawn_agent_process(
            client,
            config.command,
            *config.args,
            cwd=config.work_dir,
            transport_kwargs={
                "stderr": asyncio.subprocess.DEVNULL,
                "limit": 10 * 1024 * 1024,
            },
        ) as (agent, _):
            handle = await self._open(agent, session_id, is_new)
            client.active_session = handle
            try:
                result = await agent.prompt(
                    session_id=handle,
                    prompt=[TextContentBlock(type="text", text=prompt)],
                )
            except asyncio.CancelledError:
                with suppress(Exception):
                    async with asyncio.timeout(1):
                        await agent.cancel(session_id=handle)
                raise
            reason = result.stop_reason
            return Completion(
                text="".join(client.chunks) or f"ACP stopped: {reason}",
                is_error=reason != "end_turn",
                metadata={"stop_reason": reason},
            )

    async def _produce(
        self, client: TurnClient, session_id: str, is_new: bool, prompt: str
    ) -> None:
        try:
            async with asyncio.timeout(self._config.timeout_seconds):
                completion = await self._prompt(client, session_id, is_new, prompt)
        except TimeoutError:
            completion = Completion(text="ACP agent timed out", is_error=True)
        except Exception as exc:
            logger.exception("ACP agent failed")
            completion = Completion(text=f"ACP agent failed: {exc}", is_error=True)
        client.events.put_nowait(completion)

    async def run(
        self,
        session_id: str,
        prompt: str,
        is_new: bool,
        context: dict[str, str] | None = None,
        system_prompt: str | None = None,
    ) -> AsyncIterator[BridgeEvent]:
        if system_prompt:
            prompt = (
                f"<system_directives>\n{system_prompt}\n</system_directives>"
                f"\n\n{prompt}"
            )
        client = TurnClient()
        task = asyncio.create_task(self._produce(client, session_id, is_new, prompt))
        try:
            while True:
                event = await client.events.get()
                yield event
                if isinstance(event, Completion):
                    return
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
