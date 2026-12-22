from datetime import datetime, timezone

from app_intel.playstore import listing_from_scraper

# Trimmed from a real google-play-scraper response for Signal.
SIGNAL = {
    "appId": "org.thoughtcrime.securesms",
    "title": "Signal Private Messenger",
    "developer": "Signal Foundation",
    "genre": "Communication",
    "version": "8.37.3",
    "updated": 1795462274,
    "installs": "100,000,000+",
    "realInstalls": 208279017,
    "score": 4.4997506,
}


def test_maps_the_store_fields_we_keep():
    listing = listing_from_scraper(SIGNAL)

    assert listing.package == "org.thoughtcrime.securesms"
    assert listing.title == "Signal Private Messenger"
    assert listing.developer == "Signal Foundation"
    assert listing.category == "Communication"
    assert listing.installs == 208279017
    assert listing.rating == 4.4997506
    assert listing.version_name == "8.37.3"


def test_converts_the_update_time_to_utc():
    listing = listing_from_scraper(SIGNAL)

    assert listing.updated_at == datetime(2026, 11, 23, 19, 31, 14, tzinfo=timezone.utc)


def test_names_the_version_by_update_date_when_the_store_hides_it():
    # Some apps show "Varies with device" instead of a version number.
    listing = listing_from_scraper({**SIGNAL, "version": "Varies with device"})

    assert listing.version_name == "updated-2026-11-23"


def test_names_the_version_by_update_date_when_the_version_is_missing():
    listing = listing_from_scraper({**SIGNAL, "version": None})

    assert listing.version_name == "updated-2026-11-23"


def test_names_the_version_unknown_when_the_store_gives_nothing_to_go_on():
    listing = listing_from_scraper({**SIGNAL, "version": None, "updated": None})

    assert listing.version_name == "unknown"
    assert listing.updated_at is None
