"""Build the objects `ask_app` needs from settings. Shared by the CLI and the desktop app."""

import shutil

from app_intel.ask import AskError, GeminiAskModel
from app_intel.search import RipgrepSearcher
from app_intel.settings import Settings


class MissingApiKeyError(AskError):
    """No Gemini API key in the environment or the secrets file."""


def build_ask_dependencies(settings: Settings) -> tuple[RipgrepSearcher, GeminiAskModel]:
    """Return `(searcher, model)`, or raise `MissingApiKeyError` if there is no key."""
    api_key = settings.resolve_gemini_api_key()
    if not api_key:
        raise MissingApiKeyError(
            "Gemini API key not found. Set GEMINI_API_KEY or save it to "
            f"{settings.gemini_key_file}"
        )
    searcher = RipgrepSearcher(shutil.which(settings.rg) or settings.rg)
    return searcher, GeminiAskModel(api_key)
