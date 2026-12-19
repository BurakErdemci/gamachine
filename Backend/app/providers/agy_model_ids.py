"""Read-time replacements for retired provider model IDs."""
from typing import Tuple


AGY_MODEL_REPLACEMENTS = {
    "agy-claude-sonnet-4-6": "agy-claude-sonnet-5-5",
    "agy-claude-opus-4-6": "agy-claude-opus-5-5",
    "gemini-4-argon": "gemini-4-carbon",
    "gemini-4-orchestrator-argon": "gemini-4-orchestrator-carbon",
    "gemini-pro-orchestrator-g1-pro": "gemini-4-orchestrator-carbon",
    "gemini-3.5-flash": "gemini-helium",
    "gemini-3.6-flash": "gemini-helium",
    "gemini-3.7-flash": "gemini-helium",
    "gemini-3.8-flash": "gemini-helium",
    "gemini-helium-low": "gemini-helium",
    "gemini-helium-medium": "gemini-helium",
    "gemini-helium-high": "gemini-helium",
    "gemini-helium-xhigh": "gemini-helium",
}
_ARGON_ALIAS_PREFIXES = ("gemini-4-argon-", "gemini-3.1-pro-")
_FLASH_ALIAS_PREFIXES = (
    "gemini-3.5-flash-", "gemini-3.6-flash-", "gemini-3.7-flash-", "gemini-3.8-flash-",
)

_SUBSCRIPTION_MODEL_REPLACEMENTS = {
    "gpt-5.5": "gpt-6.1-sol",
    "gpt-5.4": "gpt-6.1-terra",
    "gpt-5.4-mini": "gpt-5.6-luna",
    "gpt-5.6-sol": "gpt-6.2-sol",
    "gpt-5.6-terra": "gpt-6.1-terra",
    "copilot-claude-fable-5": "copilot-claude-sonnet-5",
    "copilot-claude-opus-4.8": "copilot-claude-sonnet-5",
    "copilot-claude-haiku-4.5": "copilot-gpt-5.6-luna",
    "copilot-gpt-5.5": "copilot-gpt-5.6-sol",
    "copilot-gpt-5.4-mini": "copilot-gpt-5.6-luna",
    "copilot-gemini-3.1-pro-preview": "copilot-gemini-4-hydrogen",
}

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"

_API_MODEL_REPLACEMENTS = {
    "google": {
        "gemini-3.7-flash": "gemini-3.8-flash",
        "gemini-3.5-flash": "gemini-3.6-flash",
        "gemini-2.5-pro": "gemini-3.8-flash",
        "gemini-2.5-flash": "gemini-3.5-flash-lite",
        "gemini-2.0-flash": "gemini-3.6-flash",
        "gemini-4-argon": "gemini-4-carbon",
    },
    "groq": {"llama-3.3-70b-versatile": DEFAULT_GROQ_MODEL},
    "deepseek": {
        "deepseek-v4-flash": "deepseek-flash",
        "deepseek-v4-flash-vision-exp": "deepseek-flash",
    },
}


def api_model_replacement(provider_type: str, model_name: str) -> str:
    return _API_MODEL_REPLACEMENTS.get(provider_type, {}).get(model_name, model_name)


def normalize_model(provider_type: str, model_name: str) -> Tuple[str, str]:
    """Resolve retired model IDs when reading a saved configuration."""
    if provider_type == "subscription":
        if model_name and model_name.startswith(_ARGON_ALIAS_PREFIXES):
            model_name = "gemini-4-carbon"
        elif model_name and model_name.startswith(_FLASH_ALIAS_PREFIXES):
            model_name = "gemini-helium"
        else:
            model_name = AGY_MODEL_REPLACEMENTS.get(model_name, model_name)
            model_name = _SUBSCRIPTION_MODEL_REPLACEMENTS.get(model_name, model_name)
    elif provider_type == "api":
        model_name = api_model_replacement("google", model_name)
    else:
        model_name = api_model_replacement(provider_type, model_name)
    return provider_type, model_name
