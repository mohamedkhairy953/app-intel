"""Find the URLs an app's code mentions."""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

_URL = re.compile(r"\b(?:https?|wss?)://[^\s\"'<>\\`{}|^]+")
_TRAILING = ".,;:!?)]'"
_HOSTNAME = re.compile(r"^(?:(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*|localhost|\d{1,3}(?:\.\d{1,3}){3})$")
MAX_URL_LENGTH = 2000

# Hosts that only ever appear as XML namespaces or document types, never as endpoints.
_NAMESPACE_HOSTS = {
    "schemas.android.com",
    "www.w3.org",
    "schemas.xmlsoap.org",
    "xmlpull.org",
    "xml.org",
    "xml.apache.org",
    "ns.adobe.com",
    "java.sun.com",
    "purl.org",
}


@dataclass(frozen=True)
class UrlHit:
    url: str
    host: str
    file: str
    line: int


def host_of(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def find_urls(text: str) -> list[str]:
    """URLs with a literal host, in order of appearance."""
    urls = []
    for match in _URL.finditer(text):
        url = match.group().rstrip(_TRAILING)
        host = host_of(url)
        if (
            host
            and _HOSTNAME.match(host)
            and host not in _NAMESPACE_HOSTS
            and len(url) <= MAX_URL_LENGTH
        ):
            urls.append(url)
    return urls


def scan_urls(source_dir: Path) -> list[UrlHit]:
    """Every distinct URL in the Java files under `source_dir`, with its first location."""
    source_dir = Path(source_dir)
    seen: dict[str, UrlHit] = {}
    files = sorted(source_dir.rglob("*.java"), key=lambda p: p.relative_to(source_dir).as_posix())
    for path in files:
        relative = path.relative_to(source_dir).as_posix()
        with path.open(encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, start=1):
                if "://" not in line:
                    continue
                for url in find_urls(line):
                    seen.setdefault(url, UrlHit(url, host_of(url), relative, number))
    return list(seen.values())
