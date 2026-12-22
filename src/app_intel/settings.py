"""Where the pilot keeps things. Every value can be overridden with an APP_INTEL_* variable."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    app_list: Path
    apkeep: str
    apkeep_ini: Path | None
    source: str
    delay: float
    jadx: str
    jadx_threads: int
    rg: str = "rg"
    gemini_api_key: str | None = None
    gemini_key_file: Path | None = None
    ask_model: str = "gemini-3.5-flash-lite"
    escalate_model: str = "gemini-3.5-flash"
    budget_usd: float | None = 15.0
    provider: str = "gemini"
    groq_api_key: str | None = None
    groq_key_file: Path | None = None

    def resolve_api_key(self) -> str | None:
        """Return the API key for the active provider, or None if there is none."""
        if self.provider == "groq":
            return _read_key(self.groq_api_key, self.groq_key_file)
        return _read_key(self.gemini_api_key, self.gemini_key_file)

    def resolve_gemini_api_key(self) -> str | None:
        """Return the Gemini API key from env or the private secrets file."""
        if self.gemini_api_key:
            return self.gemini_api_key.strip() or None
        if self.gemini_key_file and self.gemini_key_file.is_file():
            key = self.gemini_key_file.read_text(encoding="utf-8").strip()
            return key or None
        return None

    @property
    def apks_dir(self) -> Path:
        return self.data_dir / "apks"

    @property
    def incoming_dir(self) -> Path:
        return self.data_dir / "incoming"

    @property
    def sources_dir(self) -> Path:
        """The app's own decompiled source, one folder per analyzed APK."""
        return self.data_dir / "sources"

    @property
    def work_dir(self) -> Path:
        """Scratch space for raw decompiler output."""
        return self.data_dir / "work"


def _read_key(value: str | None, key_file: Path | None) -> str | None:
    if value and value.strip():
        return value.strip()
    if key_file and key_file.is_file():
        return key_file.read_text(encoding="utf-8").strip() or None
    return None


GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"


def load_settings(
    env: Mapping[str, str] | None = None, project_dir: Path | None = None
) -> Settings:
    env = os.environ if env is None else env
    project_dir = Path.cwd() if project_dir is None else Path(project_dir)

    if "APP_INTEL_APKEEP_INI" in env:
        apkeep_ini = Path(env["APP_INTEL_APKEEP_INI"])
    elif "LOCALAPPDATA" in env:
        # Credentials live outside the project so they can never be committed.
        apkeep_ini = Path(env["LOCALAPPDATA"]) / "app-intel" / "secrets" / "apkeep.ini"
    else:
        apkeep_ini = None

    if "APP_INTEL_GEMINI_KEY_FILE" in env:
        gemini_key_file = Path(env["APP_INTEL_GEMINI_KEY_FILE"])
    elif "LOCALAPPDATA" in env:
        gemini_key_file = Path(env["LOCALAPPDATA"]) / "app-intel" / "secrets" / "gemini.key"
    else:
        gemini_key_file = None

    if "APP_INTEL_GROQ_KEY_FILE" in env:
        groq_key_file = Path(env["APP_INTEL_GROQ_KEY_FILE"])
    elif "LOCALAPPDATA" in env:
        groq_key_file = Path(env["LOCALAPPDATA"]) / "app-intel" / "secrets" / "groq.key"
    else:
        groq_key_file = None
    groq_api_key = env.get("APP_INTEL_GROQ_API_KEY") or env.get("GROQ_API_KEY")

    # Unless told otherwise, prefer Gemini when its key exists, else Groq if that key exists.
    provider = env.get("APP_INTEL_PROVIDER", "").strip().lower()
    if not provider:
        gemini_key = _read_key(env.get("APP_INTEL_GEMINI_API_KEY") or env.get("GEMINI_API_KEY"), gemini_key_file)
        has_groq = _read_key(groq_api_key, groq_key_file)
        provider = "groq" if has_groq and not gemini_key else "gemini"
    if provider == "groq":
        default_ask, default_escalate = GROQ_DEFAULT_MODEL, GROQ_DEFAULT_MODEL
    else:
        default_ask, default_escalate = "gemini-3.5-flash-lite", "gemini-3.5-flash"

    raw_budget = env.get("APP_INTEL_BUDGET_USD", "15.0").strip().lower()
    budget_usd = None if raw_budget in ("", "none", "off", "unlimited") else float(raw_budget)

    return Settings(
        database_url=env.get("APP_INTEL_DB", "postgresql://postgres@localhost:5432/app_intel"),
        data_dir=Path(env.get("APP_INTEL_DATA", project_dir / "data")),
        app_list=Path(env.get("APP_INTEL_APPS", project_dir / "apps.txt")),
        apkeep=env.get("APP_INTEL_APKEEP", "apkeep"),
        apkeep_ini=apkeep_ini,
        source=env.get("APP_INTEL_SOURCE", "google-play"),
        delay=float(env.get("APP_INTEL_DELAY", 10)),
        jadx=env.get("APP_INTEL_JADX", "jadx"),
        jadx_threads=int(env.get("APP_INTEL_JADX_THREADS", 8)),
        rg=env.get("APP_INTEL_RG", "rg"),
        gemini_api_key=env.get("APP_INTEL_GEMINI_API_KEY") or env.get("GEMINI_API_KEY"),
        gemini_key_file=gemini_key_file,
        ask_model=env.get("APP_INTEL_ASK_MODEL", default_ask),
        escalate_model=env.get("APP_INTEL_ESCALATE_MODEL", default_escalate),
        budget_usd=budget_usd,
        provider=provider,
        groq_api_key=groq_api_key,
        groq_key_file=groq_key_file,
    )
