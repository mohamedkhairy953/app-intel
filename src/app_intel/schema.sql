-- App catalog for the pilot. Safe to run repeatedly.

CREATE TABLE IF NOT EXISTS apps (
    package          text PRIMARY KEY,
    title            text,
    developer        text,
    category         text,
    installs         bigint,
    rating           real,
    first_seen_at    timestamptz NOT NULL DEFAULT now()
);

-- One row per version of an app that Discover has seen in the store.
-- Acquire fills in the apk_* columns once the file is in the APK store.
CREATE TABLE IF NOT EXISTS app_versions (
    id               bigserial PRIMARY KEY,
    package          text NOT NULL REFERENCES apps (package),
    version_name     text NOT NULL,
    store_updated_at timestamptz,
    discovered_at    timestamptz NOT NULL DEFAULT now(),
    status           text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'acquired', 'failed')),
    apk_sha256       text,
    apk_size         bigint,
    apk_file         text,
    acquired_at      timestamptz,
    error            text,
    UNIQUE (package, version_name)
);
