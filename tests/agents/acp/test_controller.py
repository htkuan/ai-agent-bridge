from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agent_bridge import app
from agent_bridge.agents.acp.config import AcpConfig
from agent_bridge.agents.acp.controller import AcpController
from agent_bridge.bridge.events import Completion, StatusUpdate, TextDelta
from agent_bridge.bridge.pipeline import TurnContext, run_agent
from agent_bridge.bridge.request import BridgeRequest
from agent_bridge.config import AppConfig
from tests.fakes import acp_cli


def config(path: Path, mode: str) -> AcpConfig:
    return AcpConfig(path, sys.executable, (acp_cli.__file__, mode, "first"), 5)


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["resume", "load", "single"])
async def test_followup_after_restart(tmp_path: Path, mode: str):
    profile = config(tmp_path, mode)
    first = [e async for e in AcpController(profile).run("s", "hello", True)]
    assert first[0] == StatusUpdate("Read", "")
    assert first[1] == TextDelta("first")
    controller = AcpController(profile)
    second = [e async for e in controller.run("s", "again", False)]
    assert isinstance(second[-1], Completion)
    if mode == "single":
        assert second[-1].is_error
        assert "single turns" in second[-1].text
    else:
        reply = f"session/{mode} native"
        assert second[-1].text == reply
        assert [e.text for e in second if isinstance(e, TextDelta)] == [reply]
    await controller.cleanup_session("s")
    assert (tmp_path / ".agent-bridge" / "acp-sessions.json").read_text() == "{}"


@pytest.mark.integration
async def test_profile_routing_and_directives(tmp_path: Path):
    profiles = tmp_path / "profiles.toml"
    profiles.write_text(f"""
[acp.profiles.research]
command = "{sys.executable}"
args = ["{acp_cli.__file__}", "echo", "unused"]
work_dir = "{tmp_path}"
""")
    settings = AppConfig.from_env(
        {
            "AGENT_BRIDGE_CLAUDE_WORK_DIR": str(tmp_path),
            "AGENT_BRIDGE_PROFILES_PATH": str(profiles),
            "AGENT_BRIDGE_DEFAULT_AGENT": "research",
            "AGENT_BRIDGE_ACP_TIMEOUT_SECONDS": "15",
        }
    )
    app._check_agent_prerequisites(settings)
    assert settings.acp_profiles["research"].timeout_seconds == 15
    agent = app._build_named_controllers(settings)["research"]
    events = [e async for e in agent.run("s", "msg", True, system_prompt="rules")]
    assert events[-1].text == "<system_directives>\nrules\n</system_directives>\n\nmsg"


@pytest.mark.integration
async def test_timeout(tmp_path: Path):
    controller = AcpController(
        AcpConfig(tmp_path, sys.executable, (acp_cli.__file__, "hang", ""), 1)
    )
    events = [e async for e in controller.run("s", "hello", True)]
    assert events == [Completion(text="ACP agent timed out", is_error=True)]


@pytest.mark.parametrize(
    "name,table",
    [
        ("default", {}),
        ("bot", 1),
        ("bot", {"typo": 1}),
        ("bot", {}),
        ("bot", {"work_dir": "."}),
        ("bot", {"work_dir": ".", "command": "abc", "timeout_seconds": 0}),
    ],
)
def test_invalid_profiles(name, table):
    with pytest.raises(ValueError):
        AcpConfig.profiles_from_data({name: table}, {})


def test_prerequisites(tmp_path: Path):
    with pytest.raises(ValueError, match="work_dir"):
        config(tmp_path / "missing", "load").check_prerequisites()
    with pytest.raises(ValueError, match="executable"):
        AcpConfig(tmp_path, "missing-acp-executable").check_prerequisites()


@pytest.mark.integration
async def test_ephemeral_turn_releases_handle(tmp_path: Path):
    ctx = TurnContext(
        request=BridgeRequest("heartbeat:tick:1", "hello", resumable=False),
        controller=AcpController(config(tmp_path, "load")),
        session_id="one-shot",
        is_new=True,
    )
    events = [e async for e in run_agent(ctx)]
    assert events[-1].text == "first"
    assert (tmp_path / ".agent-bridge" / "acp-sessions.json").read_text() == "{}"
