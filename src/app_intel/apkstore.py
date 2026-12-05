"""Local APK storage, addressed by content: `<root>/<first 2 hex>/<sha256>.<ext>`."""

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StoredApk:
    sha256: str
    size: int
    path: Path


class ApkStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def path_for(self, file_name: str) -> Path:
        """Where a stored file lives, given the name recorded when it was added."""
        return self.root / file_name[:2] / file_name

    def add(self, source: Path) -> StoredApk:
        """Move a downloaded file into the store. Identical content is kept once."""
        source = Path(source)
        with source.open("rb") as handle:
            sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
        size = source.stat().st_size

        target = self.path_for(f"{sha256}{source.suffix}")
        if target.exists():
            source.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(source, target)
        return StoredApk(sha256=sha256, size=size, path=target)
