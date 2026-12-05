"""Tell third-party library code from the app's own, using known package prefixes."""

from functools import cache
from importlib import resources


@cache
def _known() -> dict[str, str]:
    """Package prefix -> library name, from libraries.txt."""
    known = {}
    text = resources.files("app_intel").joinpath("libraries.txt").read_text(encoding="utf-8")
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            prefix, name = line.split(maxsplit=1)
            known[prefix] = name
    return known


def library_for(class_name: str) -> str | None:
    """Name of the library a class belongs to, or None for the app's own code."""
    known = _known()
    package = class_name.rpartition(".")[0]
    while package:
        if package in known:
            return known[package]
        package = package.rpartition(".")[0]
    return None
