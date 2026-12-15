# ACP agents

Use the same controller for agents that speak [Agent Client Protocol v1](https://agentclientprotocol.com/protocol/v1/initialization)
over stdio. Install and authenticate the executable on the bridge host first.
The SDK launches it with a limited inherited environment. Use credentials
available through the agent's local login. Keep secrets out of arguments.

Add a profile to the file selected by `AGENT_BRIDGE_PROFILES_PATH`.

```toml
[acp.profiles.review]
command = "opencode"
args = ["acp"]
work_dir = "/repos/backend"
timeout_seconds = 600
```

Set `AGENT_BRIDGE_DEFAULT_AGENT=review`, map a Slack channel to `review`,
or pass `"agent": "review"` to the webhook. The app also requires a valid
`AGENT_BRIDGE_CLAUDE_WORK_DIR` for its built-in controller. Give each backend
a distinct profile name so changing routes creates fresh sessions.

- `command` must be an executable name on PATH or an absolute executable path.
  The bridge passes `args` as separate arguments without shell expansion.
- `work_dir` is required and must exist. It sets the process and session
  working directory. The agent's own sandbox determines access.
- `timeout_seconds` overrides `AGENT_BRIDGE_ACP_TIMEOUT_SECONDS` (default 600).

Each turn starts a process, initializes ACP and opens a session. The controller
stores native IDs in `<work_dir>/.agent-bridge/acp-sessions.json`. It prefers
`session/resume`, then `session/load` with history replay suppressed. A missing
mapping starts a fresh conversation. A failed restore returns an error and keeps
the mapping. Agents advertising neither capability can handle one-shot requests
and the first message in a thread. Follow-ups report an error. One-shot IDs
are discarded on turn exit, and tracked IDs expire with the bridge session.

Platform directives precede the user text in a tagged block. The bridge
streams text and tool status and records the stop reason on completion.
The client cancels permission requests and offers no client-side file,
terminal or interactive input capabilities. Agents may still run their own
tools under their configured permissions. A timeout cancels the active prompt
and closes the transport.
