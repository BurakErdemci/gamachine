"""Read-time replacements for removed subscription agy model IDs."""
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


def normalize_model(provider_type: str, model_name: str) -> Tuple[str, str]:
    """Migrate removed agy IDs on read, without changing API or other CLI IDs."""
    if provider_type == "subscription":
        if model_name and model_name.startswith(_ARGON_ALIAS_PREFIXES):
            model_name = "gemini-4-carbon"
        elif model_name and model_name.startswith(_FLASH_ALIAS_PREFIXES):
            model_name = "gemini-helium"
        else:
            model_name = AGY_MODEL_REPLACEMENTS.get(model_name, model_name)
    return provider_type, model_name
