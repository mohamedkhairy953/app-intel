"""The fixed list of apps the pilot follows: one package name per line."""

from pathlib import Path


def read_app_list(path: Path) -> list[str]:
    """Return package names in file order, skipping blanks, `#` comments and repeats."""
    packages: dict[str, None] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            packages.setdefault(name)
    return list(packages)
