"""Google Play store listings: the metadata Discover keeps for each app."""

from dataclasses import dataclass
from datetime import datetime, timezone

HIDDEN_VERSION = "Varies with device"


@dataclass(frozen=True)
class StoreListing:
    package: str
    title: str | None
    developer: str | None
    category: str | None
    installs: int | None
    rating: float | None
    version_name: str
    updated_at: datetime | None


def listing_from_scraper(raw: dict) -> StoreListing:
    """Convert a google-play-scraper result into the fields we keep."""
    updated = raw.get("updated")
    updated_at = datetime.fromtimestamp(updated, tz=timezone.utc) if updated else None

    version_name = raw.get("version")
    if not version_name or version_name == HIDDEN_VERSION:
        # The store page shows no version, so the update date identifies the release.
        version_name = f"updated-{updated_at:%Y-%m-%d}" if updated_at else "unknown"

    return StoreListing(
        package=raw["appId"],
        title=raw.get("title"),
        developer=raw.get("developer"),
        category=raw.get("genre"),
        installs=raw.get("realInstalls"),
        rating=raw.get("score"),
        version_name=version_name,
        updated_at=updated_at,
    )


def fetch_listing(package: str) -> StoreListing:
    """Fetch an app's current listing from the Play Store website."""
    from google_play_scraper import app

    return listing_from_scraper(app(package, lang="en", country="us"))
