from pathlib import Path

import pytest

from app_intel.search import CodeMatch, RipgrepSearcher, SearchError, search_code


@pytest.fixture
def sample_tree(tmp_path):
    (tmp_path / ".gitignore").write_text("data/\n", encoding="utf-8")
    sources = tmp_path / "sources" / "abcd1234"
    (sources / "com" / "example" / "app").mkdir(parents=True)
    (sources / "com" / "example" / "data").mkdir(parents=True)
    (sources / "com" / "example" / ".hidden").mkdir(parents=True)

    (sources / "com" / "example" / "app" / "Main.java").write_text(
        'package com.example.app;\nclass Main {\n  String token = "--pre=bad";\n  String url = "https://api.example.com";\n}\n',
        encoding="utf-8",
    )
    (sources / "com" / "example" / "data" / "Store.java").write_text(
        'package com.example.data;\nclass Store {\n  String endpoint = "https://data.example.com";\n}\n',
        encoding="utf-8",
    )
    (sources / "com" / "example" / ".hidden" / "Secret.java").write_text(
        'class Secret { String key = "findme"; }\n',
        encoding="utf-8",
    )
    (sources / "com" / "example" / "app" / "Long.java").write_text(
        "class Long { String s = \"findme_" + ("x" * 700) + "\"; }\n",
        encoding="utf-8",
    )
    (sources / "com" / "example" / "app" / "Notes.txt").write_text(
        "findme in txt\n",
        encoding="utf-8",
    )
    return tmp_path, sources


def _seed_analyzed(conn, package="com.example.app", version="1.0", code=10, source_dir="abcd1234"):
    conn.execute("INSERT INTO apps (package) VALUES (%s) ON CONFLICT DO NOTHING", (package,))
    vid = conn.execute(
        """
        INSERT INTO app_versions (package, version_name, status, apk_sha256, apk_size, apk_file)
        VALUES (%s, %s, 'acquired', %s, 100, %s)
        RETURNING id
        """,
        (package, version, f"{source_dir:0<64}"[:64], f"{source_dir}.apk"),
    ).fetchone()[0]
    conn.execute(
        """
        INSERT INTO analyses (version_id, status, apk_package, version_code, version_name, source_dir)
        VALUES (%s, 'done', %s, %s, %s, %s)
        """,
        (vid, package, code, version, source_dir),
    )
    conn.commit()
    return vid


def test_searches_data_packages_and_hidden_dirs_despite_gitignore(sample_tree):
    _, sources = sample_tree

    matches, truncated = RipgrepSearcher().search(sources, r"https://[a-z]+\.example\.com")

    assert not truncated
    assert sorted((m.file, m.line) for m in matches) == [
        ("com/example/app/Main.java", 4),
        ("com/example/data/Store.java", 3),
    ]


def test_searches_hidden_directories_and_respects_glob_and_case(sample_tree):
    _, sources = sample_tree

    matches, _ = RipgrepSearcher().search(
        sources, "FINDME", ignore_case=True, glob="*.java", limit=10
    )

    files = {m.file for m in matches}
    assert files == {"com/example/app/Long.java", "com/example/.hidden/Secret.java"}


def test_handles_pattern_starting_with_dash_without_flag_injection(sample_tree):
    _, sources = sample_tree

    matches, _ = RipgrepSearcher().search(sources, "--pre=bad", fixed_strings=True)

    assert len(matches) == 1
    assert matches[0].file == "com/example/app/Main.java"
    assert matches[0].line == 3


def test_truncates_long_lines_in_python(sample_tree):
    _, sources = sample_tree

    matches, _ = RipgrepSearcher(max_line_length=120).search(sources, "findme_", glob="*.java")

    assert len(matches) == 1
    assert len(matches[0].text) == 120
    assert matches[0].submatches == ((25, 32),)


def test_streams_and_stops_at_global_limit(sample_tree):
    _, sources = sample_tree

    matches, truncated = RipgrepSearcher().search(sources, "findme", limit=2)

    assert truncated is True
    assert len(matches) == 2


def test_no_matches_returns_empty_not_error(sample_tree):
    _, sources = sample_tree

    matches, truncated = RipgrepSearcher().search(sources, "no_such_symbol_xyz")

    assert matches == []
    assert truncated is False


def test_invalid_regex_raises_search_error(sample_tree):
    _, sources = sample_tree

    with pytest.raises(SearchError):
        RipgrepSearcher().search(sources, "[unclosed")


def test_missing_ripgrep_binary_raises_search_error(sample_tree):
    _, sources = sample_tree

    with pytest.raises(SearchError, match="ripgrep"):
        RipgrepSearcher(exe="no_such_rg_binary_xyz").search(sources, "Main")


def test_search_code_resolves_latest_version_by_version_code(conn, sample_tree):
    tmp_path, _ = sample_tree
    sources_root = tmp_path / "sources"
    v2_dir = sources_root / "efgh5678"
    (v2_dir / "com" / "example").mkdir(parents=True)
    (v2_dir / "com" / "example" / "New.java").write_text("class New { int x = 42; }\n")

    _seed_analyzed(conn, version="1.0", code=10, source_dir="abcd1234")
    _seed_analyzed(conn, version="2.0", code=20, source_dir="efgh5678")

    result = search_code(conn, sources_root, RipgrepSearcher(), "com.example.app", "class New")

    assert result.version_name == "2.0"
    assert result.matches == [CodeMatch("com/example/New.java", 1, "class New { int x = 42; }", ((0, 9),))]


def test_search_code_can_target_specific_version(conn, sample_tree):
    tmp_path, _ = sample_tree
    sources_root = tmp_path / "sources"
    v2_dir = sources_root / "efgh5678"
    (v2_dir / "com" / "example").mkdir(parents=True)
    (v2_dir / "com" / "example" / "New.java").write_text("class New {}\n")

    _seed_analyzed(conn, version="1.0", code=10, source_dir="abcd1234")
    _seed_analyzed(conn, version="2.0", code=20, source_dir="efgh5678")

    result = search_code(
        conn, sources_root, RipgrepSearcher(), "com.example.app", "https://api", version_name="1.0"
    )

    assert result.version_name == "1.0"
    assert [m.file for m in result.matches] == ["com/example/app/Main.java"]


def test_search_code_for_unanalyzed_app_raises_search_error(conn, tmp_path):
    with pytest.raises(SearchError, match="analyze"):
        search_code(conn, tmp_path, RipgrepSearcher(), "com.missing.app", "foo")
