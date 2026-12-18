from __future__ import annotations

import math
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from agent_bridge.env import PROCESS_ENV, Env, env_float
from agent_bridge.profile_fields import (
    field_number,
    field_path,
    field_str,
    field_str_tuple,
)


@dataclass(frozen=True)
class AcpConfig:
    work_dir: Path
    command: str
    args: tuple[str, ...] = ()
    timeout_seconds: float = 600.0

    def __post_init__(self) -> None:
        self._validate()

    def _validate(self) -> None:
        if "/" in self.command and not Path(self.command).is_absolute():
            raise ValueError("Use an absolute ACP command path or a name on PATH")
        if not self.command.strip():
            raise ValueError("ACP command is required")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("ACP timeout_seconds must be positive and finite")

    def check_prerequisites(self) -> None:
        if not self.work_dir.is_dir():
            raise ValueError(f"Invalid work_dir: {self.work_dir}")
        if not shutil.which(self.command):
            raise ValueError(f"ACP executable not found: {self.command}")

    @classmethod
    def from_env(
        cls,
        env: Env = PROCESS_ENV,
        *,
        work_dir: Path,
        command: str,
        args: tuple[str, ...] = (),
    ) -> AcpConfig:
        return cls(
            work_dir,
            command,
            args,
            env_float(env, "AGENT_BRIDGE_ACP_TIMEOUT_SECONDS", 600.0),
        )

    @classmethod
    def profiles_from_data(
        cls, data: Mapping[str, object], env: Env
    ) -> dict[str, AcpConfig]:
        profiles: dict[str, AcpConfig] = {}
        for name, raw in data.items():
            where = f"acp.profiles.{name}"
            if name == "default" or not re.fullmatch(r"[a-z0-9_-]+", name):
                raise ValueError(f"Invalid profile name in {where}")
            if not isinstance(raw, dict):
                raise ValueError(f"{where} must be a table")
            table = cast("Mapping[str, object]", raw)
            unknown = set(table) - {"work_dir", "command", "args", "timeout_seconds"}
            if unknown:
                raise ValueError(f"Unknown fields in {where}: {sorted(unknown)}")
            if "work_dir" not in table:
                raise ValueError(f"{where}.work_dir is required")
            base = cls.from_env(
                env,
                work_dir=field_path(where, table, "work_dir", Path(".")),
                command=field_str(where, table, "command", ""),
                args=field_str_tuple(where, table, "args", ()),
            )
            profiles[name] = replace(
                base,
                timeout_seconds=field_number(
                    where,
                    table,
                    "timeout_seconds",
                    base.timeout_seconds,
                ),
            )
        return profiles
