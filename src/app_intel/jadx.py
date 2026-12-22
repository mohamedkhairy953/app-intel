"""Decompile an APK to Java sources with jadx."""

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_ERROR_COUNT = re.compile(r"finished with errors, count: (\d+)")


class DecompileError(Exception):
    """jadx produced no sources. The message is stored with the version."""


@dataclass(frozen=True)
class Decompiled:
    sources_dir: Path
    resources_dir: Path
    errors: int  # methods or classes jadx could not fully decompile


class JadxDecompiler:
    def __init__(
        self,
        exe: str | Path,
        threads: int = 8,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ):
        self.exe = exe
        self.threads = threads
        self._run = run

    def decompile(self, apk: Path, out_dir: Path) -> Decompiled:
        out_dir = Path(out_dir)
        command = [
            str(self.exe),
            "-d", str(out_dir),
            "-j", str(self.threads),
            "--log-level", "ERROR",
            str(apk),
        ]  # fmt: skip
        done = self._run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        output = done.stdout or ""

        # jadx exits non-zero when any method fails, so the sources are the real signal.
        sources_dir = out_dir / "sources"
        if not sources_dir.is_dir() or not any(sources_dir.iterdir()):
            lines = [line.strip() for line in output.splitlines() if line.strip()]
            raise DecompileError(lines[-1] if lines else f"jadx produced no sources for {apk}")

        counted = _ERROR_COUNT.search(output)
        return Decompiled(
            sources_dir=sources_dir,
            resources_dir=out_dir / "resources",
            errors=int(counted.group(1)) if counted else 0,
        )
