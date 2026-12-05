"""Discover: refresh each app's store listing and queue versions we have not seen."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import psycopg

from app_intel.playstore import StoreListing


@dataclass
class DiscoverResult:
    new_versions: list[tuple[str, str]] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)


def discover(
    conn: psycopg.Connection,
    packages: Iterable[str],
    fetch: Callable[[str], StoreListing],
) -> DiscoverResult:
    """Look up every package in the store and record what changed.

    A version that is new for its app is stored as `pending`, which is what
    Acquire picks up. An app that cannot be looked up is reported in
    `errors` and does not stop the rest.
    """
    result = DiscoverResult()
    for package in packages:
        try:
            listing = fetch(package)
        except Exception as exc:  # one bad app must not end the run
            result.errors[package] = f"{type(exc).__name__}: {exc}"
            continue

        conn.execute(
            """
            INSERT INTO apps (package, title, developer, category, installs, rating)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (package) DO UPDATE SET
                title = EXCLUDED.title,
                developer = EXCLUDED.developer,
                category = EXCLUDED.category,
                installs = EXCLUDED.installs,
                rating = EXCLUDED.rating
            """,
            (
                listing.package,
                listing.title,
                listing.developer,
                listing.category,
                listing.installs,
                listing.rating,
            ),
        )
        inserted = conn.execute(
            """
            INSERT INTO app_versions (package, version_name, store_updated_at)
            VALUES (%s, %s, %s)
            ON CONFLICT (package, version_name) DO NOTHING
            RETURNING id
            """,
            (listing.package, listing.version_name, listing.updated_at),
        ).fetchone()
        conn.commit()

        if inserted:
            result.new_versions.append((listing.package, listing.version_name))
    return result
