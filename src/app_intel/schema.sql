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

-- One row per version Analyze has processed: what the APK itself says.
-- `source_dir` is the folder under the sources root holding the app's own code.
CREATE TABLE IF NOT EXISTS analyses (
    version_id       bigint PRIMARY KEY REFERENCES app_versions (id) ON DELETE CASCADE,
    status           text NOT NULL CHECK (status IN ('done', 'failed')),
    error            text,
    analyzed_at      timestamptz NOT NULL DEFAULT now(),
    apk_package      text,
    version_code     bigint,
    version_name     text,
    min_sdk          integer,
    target_sdk       integer,
    app_classes      integer,
    library_classes  integer,
    decompile_errors integer,
    source_dir       text
);

-- Facts per analyzed version.
CREATE TABLE IF NOT EXISTS permissions (
    version_id bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    name       text NOT NULL,
    PRIMARY KEY (version_id, name)
);

CREATE TABLE IF NOT EXISTS components (
    version_id bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    kind       text NOT NULL,
    name       text NOT NULL,
    exported   boolean,
    PRIMARY KEY (version_id, kind, name)
);

-- Third-party libraries found in the APK, with how many classes each has.
CREATE TABLE IF NOT EXISTS sdks (
    version_id bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    name       text NOT NULL,
    classes    integer NOT NULL,
    PRIMARY KEY (version_id, name)
);

-- URLs in the app's own code, with the first place each appears.
CREATE TABLE IF NOT EXISTS urls (
    version_id bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    url        text NOT NULL,
    host       text NOT NULL,
    file       text NOT NULL,
    line       integer NOT NULL,
    PRIMARY KEY (version_id, url)
);

-- String resources (default language).
CREATE TABLE IF NOT EXISTS strings (
    version_id bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    name       text NOT NULL,
    value      text NOT NULL,
    PRIMARY KEY (version_id, name)
);

-- The app's own classes and the file each lives in under `source_dir`.
CREATE TABLE IF NOT EXISTS classes (
    version_id bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    name       text NOT NULL,
    file       text NOT NULL,
    PRIMARY KEY (version_id, name)
);

-- Tier 2: Deep index state and DEX call graph.
CREATE TABLE IF NOT EXISTS deep_indexes (
    version_id         bigint PRIMARY KEY REFERENCES app_versions (id) ON DELETE CASCADE,
    status             text NOT NULL CHECK (status IN ('done', 'failed')),
    error              text,
    indexed_at         timestamptz NOT NULL DEFAULT now(),
    methods_count      integer,
    edges_count        integer,
    code_methods_count integer,
    mapped_lines_count integer
);

CREATE TABLE IF NOT EXISTS dex_classes (
    version_id bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    class_name text NOT NULL,
    superclass text,
    interfaces text[] NOT NULL DEFAULT '{}',
    is_app     boolean NOT NULL,
    PRIMARY KEY (version_id, class_name)
);

CREATE TABLE IF NOT EXISTS methods (
    id          bigserial PRIMARY KEY,
    version_id  bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    class_name  text NOT NULL,
    method_name text NOT NULL,
    descriptor  text NOT NULL,
    has_code    boolean NOT NULL DEFAULT false,
    is_app      boolean NOT NULL,
    file        text,
    line        integer,
    UNIQUE (version_id, class_name, method_name, descriptor)
);

CREATE INDEX IF NOT EXISTS methods_lookup_idx ON methods (version_id, class_name, method_name);
CREATE INDEX IF NOT EXISTS methods_name_idx   ON methods (version_id, method_name);

CREATE TABLE IF NOT EXISTS call_edges (
    version_id   bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    caller_id    bigint NOT NULL REFERENCES methods (id) ON DELETE CASCADE,
    callee_id    bigint NOT NULL REFERENCES methods (id) ON DELETE CASCADE,
    invoke_kinds text[] NOT NULL,
    call_count   integer NOT NULL DEFAULT 1,
    PRIMARY KEY (version_id, caller_id, callee_id)
);

CREATE INDEX IF NOT EXISTS call_edges_callee_idx    ON call_edges (version_id, callee_id);
CREATE INDEX IF NOT EXISTS call_edges_caller_id_idx ON call_edges (caller_id);
CREATE INDEX IF NOT EXISTS call_edges_callee_id_idx ON call_edges (callee_id);

-- Tracked LLM API usage for hard local spend caps across ask, eval, summarize, and embed.
CREATE TABLE IF NOT EXISTS llm_usage (
    id                 bigserial PRIMARY KEY,
    created_at         timestamptz NOT NULL DEFAULT now(),
    kind               text NOT NULL,
    package            text,
    model              text NOT NULL,
    input_tokens       integer NOT NULL DEFAULT 0,
    output_tokens      integer NOT NULL DEFAULT 0,
    estimated_cost_usd double precision NOT NULL DEFAULT 0
);

-- Tier 2: LLM summaries of meaningful source files, with local embeddings for semantic search.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS class_summaries (
    version_id     bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    file           text NOT NULL,
    class_name     text NOT NULL,
    suggested_name text NOT NULL,
    summary        text NOT NULL,
    model          text NOT NULL,
    embedding      vector(384),
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (version_id, file)
);
