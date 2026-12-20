import asyncio
from typing import Dict, Any

import process_tree
from . import cli_base
from .api_providers import GeminiProvider, OllamaProvider, OpenAICompatibleProvider, AnthropicProvider, DEFAULT_GROQ_MODEL
from .agy_model_ids import normalize_model
from .claude_provider import ClaudeCodeProvider
from .codex_provider import CodexProvider
from .agy_provider import AgyProvider
from .cursor_provider import CursorProvider
from .copilot_provider import CopilotProvider
from .opencode_provider import OpenCodeProvider
from .kimi_provider import KimiProvider
from .cli_base import BaseCLIProvider as CLIProvider
from .base import AIProvider
from .families import subscription_family


def _persistent_providers():
    from . import agy_session, claude_sdk_session, codex_session
    return claude_sdk_session, codex_session, agy_session


def live_session_ids():
    return set(cli_base.UNREAPED).union(*(p.live_session_ids() for p in _persistent_providers()))


def _live_sessions(cid):
    sessions = {}
    for provider in _persistent_providers():
        session = getattr(provider, "release_candidate", provider.peek_session)(cid)
        if session is not None and (session.is_live or getattr(session, "_job", None) is not None):
            sessions[provider] = session
    return sessions


def has_live_session(cid):
    return bool(_live_sessions(cid) or cli_base.UNREAPED.get(cid))


def _process(session):
    transport = getattr(getattr(session, "_client", None), "_transport", None)
    return (getattr(transport, "_process", None) or getattr(session, "_proc", None)
            or getattr(session, "_active_process", None))


def _snapshot(process, session):
    pid = getattr(process, "pid", None)
    if pid and process_tree.has_running_shell_work(pid) is not False:
        return None
    descendants = cli_base.CliDescendants()
    if getattr(process, "returncode", None) is not None:
        # An exited launcher's job is still ours. Its PID may already
        # belong to a new process, so never walk that PID's descendants.
        return descendants
    # Claude runs with strict MCP config. Without a stdio registration,
    # its children are user work, even when no shell is left to report it.
    from . import claude_sdk_session
    sdk = isinstance(session, claude_sdk_session.ClaudeSDKSession)
    if sdk and not any(
        isinstance(entry, dict) and entry.get("command") for entry in session.mcp_servers.values()
    ):
        return descendants
    return descendants if descendants.capture(pid, allow_partial=sdk) else None


def _busy(session, idle_s):
    return (getattr(session, "_active_gate_ids", None)
            or getattr(session, "unprompted_turn_active", False)
            or (hasattr(session, "idle_for_release") and not session.idle_for_release(idle_s)))


async def release_idle_session(cid, idle_s, blocked):
    """Check all the chat's providers before detaching any of them. The
    returned task, shared by sweep and agent_close, confirms tree exit."""
    from . import codex_session

    sessions = _live_sessions(cid)
    if any(_busy(s, idle_s) for s in sessions.values()):
        return False
    processes = {p: _process(s) for p, s in sessions.items()}
    trees = list(cli_base.UNREAPED.get(cid, ()))
    codex_tree = None
    for provider, process in processes.items():
        if process is not None:
            tree = await asyncio.to_thread(_snapshot, process, sessions[provider])
            if tree is None:
                return False
            if provider is codex_session:
                codex_tree = tree
            else:
                trees.append(tree)

    # Snapshotting can yield to an incoming turn. Recheck identity, queued
    # rows, approvals and locks before the providers synchronously retire.
    if blocked() or sessions != _live_sessions(cid):
        return False
    for provider, session in sessions.items():
        if _process(session) is not processes[provider] or _busy(session, idle_s):
            return False

    tasks = []
    for provider in _persistent_providers():
        if provider is codex_session:
            attempt = await provider.release_idle_session(cid, idle_s, tree=codex_tree)
        else:
            attempt = await provider.release_idle_session(cid, idle_s)
        if not attempt and provider in sessions:
            return False
        if isinstance(attempt, asyncio.Task):
            tasks.append(attempt)
        elif attempt:
            return True

    if not tasks and not trees:
        return False

    async def confirm():
        results = await asyncio.gather(*tasks, return_exceptions=True)
        exits = await asyncio.gather(*(tree.confirm(cid) for tree in trees))
        return all(result is True for result in results) and all(exits)

    if not trees and len(tasks) == 1:
        return tasks[0]
    return asyncio.create_task(confirm())


def subscription_provider_class(model_name: str):
    """Looked up at call time so a patched provider name is honoured."""
    return {
        "cursor": CursorProvider,
        "copilot": CopilotProvider,
        "opencode": OpenCodeProvider,
        "codex": CodexProvider,
        "kimi": KimiProvider,
        "agy": AgyProvider,
        "claude": ClaudeCodeProvider,
    }[subscription_family(model_name)]


class AIProviderManager:
    @staticmethod
    def get_provider(config: Dict[str, Any]) -> AIProvider:
        p_type = config.get("provider_type", "")
        m_name = config.get("model_name")
        api_key = config.get("api_key", "")

        if p_type == "anthropic" and api_key:
            return AnthropicProvider(api_key=api_key, model_name=m_name)
        elif p_type == "google" and api_key:
            return GeminiProvider(api_key=api_key, model_name=m_name)
        elif p_type == "openai" and api_key:
            return OpenAICompatibleProvider(api_key=api_key, base_url="https://api.openai.com/v1", model_name=m_name or "gpt-5.5")
        elif p_type == "deepseek" and api_key:
            _, m_name = normalize_model(p_type, m_name)
            return OpenAICompatibleProvider(api_key=api_key, base_url="https://api.deepseek.com", model_name=m_name or "deepseek-v4-pro")
        elif p_type == "groq" and api_key:
            _, m_name = normalize_model(p_type, m_name)
            return OpenAICompatibleProvider(api_key=api_key, base_url="https://api.groq.com/openai/v1", model_name=m_name or DEFAULT_GROQ_MODEL)
        elif p_type == "openrouter" and api_key:
            return OpenAICompatibleProvider(api_key=api_key, base_url="https://openrouter.ai/api/v1", model_name=m_name or "openai/gpt-5.5")
        elif p_type == "moonshot" and api_key:
            # Uluslararası endpoint (.ai) — K3 dahil; .cn Çin bölgesine özel
            return OpenAICompatibleProvider(api_key=api_key, base_url="https://api.moonshot.ai/v1", model_name=m_name or "kimi-k3")
        elif p_type == "z-ai" and api_key:
            return OpenAICompatibleProvider(api_key=api_key, base_url="https://api.z.ai/api/paas/v4", model_name=m_name or "glm-5.2")
        elif p_type == "nvidia" and api_key:
            # NVIDIA NIM (build.nvidia.com) — tek nvapi- key ile 100+ ücretsiz model,
            # OpenAI-uyumlu endpoint (~40 RPM free tier)
            return OpenAICompatibleProvider(api_key=api_key, base_url="https://integrate.api.nvidia.com/v1", model_name=m_name or "z-ai/glm-5.2")
        elif p_type == "subscription":
            # m_name burada binary adıdır (claude, codex, agy, cursor-*, copilot-*, opencode:*)
            name = m_name or "claude"
            return subscription_provider_class(name)(binary_name=name)
        elif p_type == "ollama":
            return OllamaProvider(model_name=m_name)

        cloud_providers = ("anthropic", "google", "openai", "deepseek", "groq", "openrouter", "moonshot", "z-ai", "nvidia")
        if p_type in cloud_providers and not api_key:
            raise ValueError(
                f"⚠️ {p_type.capitalize()} için API key girilmedi. "
                f"Lütfen Ayarlar'dan API key'inizi girin."
            )

        return OllamaProvider(model_name=m_name)
