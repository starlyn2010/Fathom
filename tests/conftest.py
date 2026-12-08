from __future__ import annotations

import os
import sys
from dataclasses import replace
from typing import Any, Dict, List, Optional

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.agent.loop import AgentLoop
from core.agent.subagent import SubagentRunner
from core.config import AgentLimits, LLMSettings, PolicySettings, Settings
from core.context.assembler import ContextAssembler
from core.llm.types import LLMResult
from core.memory.dynamic_memory import DynamicMemory
from core.memory.engine import MemoryEngine
from core.observability.trace import Tracer
from core.security.policy import PolicyEngine
from core.tools.registry import ToolRegistry


class ScriptedGateway:
    """Deterministic stand-in for the LLM. No model, no network, no randomness."""

    def __init__(self, responses: Optional[List[str]] = None, default: Any = None):
        self.responses = list(responses or [])
        self.default = default if default is not None else "<final>ok</final>"
        self.calls: List[List[Dict[str, str]]] = []

    def chat(self, messages, max_tokens=None, temperature=None, timeout=None) -> LLMResult:
        self.calls.append([dict(message) for message in messages])
        if self.responses:
            text = self.responses.pop(0)
        elif callable(self.default):
            text = self.default(len(self.calls))
        else:
            text = self.default
        return LLMResult(
            text=text,
            prompt_tokens=80,
            completion_tokens=20,
            duration=0.01,
            backend="fake",
        )


def build_loop(
    gateway,
    root,
    *,
    require=(),
    auto_readonly=True,
    max_steps=6,
    max_tool_calls=8,
    max_total_tokens=6000,
    repeat_action_limit=2,
    max_calls_per_step=3,
    max_wall_seconds=30,
    approval_callback=None,
    subagents=False,
    subagent_max_steps=2,
    permission_mode="balanced",
    reviewer=None,
    max_reviews=12,
    autocompact=True,
    autocompact_folds=2,
    autocompact_model=False,
    input_budget=None,
):
    policy_settings = PolicySettings(
        workspace_root=str(root),
        auto_approve_readonly=auto_readonly,
        require_approval=tuple(require),
        max_write_bytes=200_000,
        max_read_bytes=200_000,
        max_command_output=10_000,
        permission_mode=permission_mode,
    )
    limits = AgentLimits(
        max_steps=max_steps,
        max_tool_calls=max_tool_calls,
        max_total_tokens=max_total_tokens,
        repeat_action_limit=repeat_action_limit,
        max_calls_per_step=max_calls_per_step,
        max_wall_seconds=max_wall_seconds,
        tool_timeout_sec=15,
        max_observation_chars=1500,
        max_reviews=max_reviews,
        autocompact=autocompact,
        autocompact_folds=autocompact_folds,
        autocompact_model=autocompact_model,
    )
    policy = PolicyEngine(policy_settings)
    tools = ToolRegistry(policy, limits)
    tracer = Tracer(os.path.join(str(root), "traces.jsonl"), os.path.join(str(root), "audit.jsonl"), enabled=False)
    memory = MemoryEngine(os.path.join(str(root), "data"), max_units=50, max_context_chars=400)
    dynamic = DynamicMemory(token_limit=2048, preserve_recent_turns=4, summary_soft_limit=300)
    assembler = ContextAssembler(2048, 200, max_memory_chars=500, max_observation_chars=1500)
    if input_budget:
        assembler.input_budget = int(input_budget)
    loop = AgentLoop(
        gateway=gateway,
        tools=tools,
        policy=policy,
        limits=limits,
        assembler=assembler,
        tracer=tracer,
        dynamic_memory=dynamic,
        memory=memory,
        approval_callback=approval_callback,
        reviewer=reviewer,
    )
    if subagents:
        settings = Settings(
            base_path=str(root),
            llm=LLMSettings(context_window=2048, max_tokens=200),
            limits=limits,
            policy=policy_settings,
        )
        tools.allow_subagents = True
        runner = SubagentRunner(
            gateway=gateway,
            policy=policy,
            tracer=tracer,
            settings=settings,
            enabled=True,
            max_steps=subagent_max_steps,
        )
        tools.subagent_runner = runner.run
        tools.subagent_many = runner.run_many
    return loop, tools, policy, memory, dynamic


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "a.txt").write_text("hola mundo", encoding="utf-8")
    (tmp_path / "module.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "dupe.txt").write_text("x = 1\nx = 1\n", encoding="utf-8")
    (tmp_path / ".env").write_text("NOVA_GITHUB_TOKEN=secret\n", encoding="utf-8")
    return tmp_path
