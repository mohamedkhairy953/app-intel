"""Download APKs with the apkeep command-line tool."""

import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from app_intel.acquire import DownloadError

# Google tokens that apkeep might echo; they must never reach logs or the database.
_TOKENS = re.compile(r"(?:aas_et|oauth2_4)/[A-Za-z0-9_./=+-]+|ya29\.[A-Za-z0-9_.-]+")


class ApkeepDownloader:
    """Runs apkeep for one app at a time.

    `source` is `google-play` (needs `ini`, a file holding the account email
    and token) or `apk-pure` (a mirror that needs no account).
    """

    def __init__(
        self,
        exe: str | Path,
        source: str = "google-play",
        ini: Path | None = None,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ):
        if source == "google-play" and ini is None:
            raise ValueError("Google Play downloads need a credentials file (ini)")
        self.exe = exe
        self.source = source
        self.ini = ini
        self._run = run

    def download(self, package: str, dest_dir: Path) -> Path:
        command = [str(self.exe), "-a", package, "-d", self.source]
        if self.source == "google-play":
            command += ["-i", str(self.ini)]
        command.append(str(dest_dir))

        done = self._run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        output = _TOKENS.sub("<hidden>", done.stdout or "")
        lines = [line.strip() for line in output.splitlines() if line.strip()]

        # apkeep can exit 0 after a failed download, so the file is the real signal.
        files = sorted(p for p in Path(dest_dir).glob(f"{package}.*") if p.is_file())
        if done.returncode != 0 or not files:
            raise DownloadError(lines[-1] if lines else f"apkeep produced no file for {package}")
        return files[0]
