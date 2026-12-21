"""Build the objects `ask_app` needs from settings. Shared by the CLI and the desktop app."""

import shutil

from app_intel.ask import AskError, AskModel, GeminiAskModel
from app_intel.openai_compat import OpenAICompatAskModel
from app_intel.search import RipgrepSearcher
from app_intel.settings import Settings


class MissingApiKeyError(AskError):
    """No API key for the active provider in the environment or the secrets file."""


def build_ask_dependencies(settings: Settings) -> tuple[RipgrepSearcher, AskModel]:
    """Return `(searcher, model)` for the active provider, or raise `MissingApiKeyError`."""
    api_key = settings.resolve_api_key()
    if not api_key:
        if settings.provider == "groq":
            raise MissingApiKeyError(
                "Groq API key not found. Set GROQ_API_KEY or save it to "
                f"{settings.groq_key_file}"
            )
        raise MissingApiKeyError(
            "Gemini API key not found. Set GEMINI_API_KEY or save it to "
            f"{settings.gemini_key_file}"
        )
    searcher = RipgrepSearcher(shutil.which(settings.rg) or settings.rg)
    if settings.provider == "groq":
        # Groq's free tier allows 8,000 tokens per minute, so keep each request well under that.
        return searcher, OpenAICompatAskModel(api_key, max_context_tokens=5500)
    return searcher, GeminiAskModel(api_key)
