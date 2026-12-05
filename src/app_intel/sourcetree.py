"""Strip third-party library code from decompiled sources, keeping the app's own."""

import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from app_intel.libraries import library_for


@dataclass(frozen=True)
class AppClass:
    name: str  # dotted class name, e.g. com.example.app.Main
    file: str  # path inside the app folder, with forward slashes


@dataclass(frozen=True)
class SourceSplit:
    app_classes: list[AppClass]
    libraries: dict[str, int]  # library name -> number of classes found


def split_sources(decompiled_sources: Path, app_dir: Path) -> SourceSplit:
    """Move the app's own classes into `app_dir` and count the library classes left behind."""
    decompiled_sources = Path(decompiled_sources)
    app_dir = Path(app_dir)
    app_classes = []
    libraries: Counter[str] = Counter()

    for path in decompiled_sources.rglob("*.java"):
        relative = path.relative_to(decompiled_sources)
        class_name = ".".join(relative.with_suffix("").parts)
        library = library_for(class_name)
        if library:
            libraries[library] += 1
            continue
        target = app_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(path, target)
        app_classes.append(AppClass(class_name, relative.as_posix()))

    app_classes.sort(key=lambda c: c.name)
    return SourceSplit(app_classes=app_classes, libraries=dict(libraries))
