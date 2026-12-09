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
    )
