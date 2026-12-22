import shutil
import zipfile
from pathlib import Path

import pytest

from app_intel.apkstore import ApkStore
from app_intel.dex import DexCallGraphExtractor
from app_intel.index import DeepIndexError, build_deep_index

FIXTURE_DEX = Path(__file__).parent / "fixtures" / "sample.dex"
FIXTURE_SRC = Path(__file__).parent / "fixtures" / "dex_sample"


def _seed_analyzed_sample(conn, apks: ApkStore, sources_root: Path, tmp_path: Path, package="com.example.sample"):
    apk_src = tmp_path / "sample.apk"
    with zipfile.ZipFile(apk_src, "w") as zf:
        zf.writestr("classes.dex", FIXTURE_DEX.read_bytes())
    stored = apks.add(apk_src)
    source_dir = stored.sha256[:16]
    shutil.copytree(FIXTURE_SRC, sources_root / source_dir, dirs_exist_ok=True)

    conn.execute("INSERT INTO apps (package) VALUES (%s) ON CONFLICT DO NOTHING", (package,))
    vid = conn.execute(
        """
        INSERT INTO app_versions (package, version_name, status, apk_sha256, apk_size, apk_file)
        VALUES (%s, '1.0', 'acquired', %s, %s, %s)
        RETURNING id
        """,
        (package, stored.sha256, stored.size, stored.path.name),
    ).fetchone()[0]
    conn.execute(
        """
        INSERT INTO analyses (version_id, status, apk_package, version_code, version_name, source_dir)
        VALUES (%s, 'done', %s, 100, '1.0', %s)
        """,
        (vid, package, source_dir),
    )
    conn.commit()
    return vid, source_dir


def test_build_deep_index_populates_tables_and_line_locations(conn, tmp_path):
    apks = ApkStore(tmp_path / "apks")
    sources = tmp_path / "sources"
    vid, _ = _seed_analyzed_sample(conn, apks, sources, tmp_path)

    result = build_deep_index(conn, apks, sources, DexCallGraphExtractor())

    assert result.indexed == [("com.example.sample", "1.0")]
    assert result.failed == {}

    row = conn.execute(
        "SELECT status, methods_count, edges_count, code_methods_count, mapped_lines_count FROM deep_indexes WHERE version_id = %s",
        (vid,),
    ).fetchone()
    assert row[0] == "done"
    assert row[1] > 0 and row[2] > 0
    assert row[3] > 0 and row[4] > 0

    loc = conn.execute(
        "SELECT file, line FROM methods WHERE version_id = %s AND class_name = 'com.example.sample.SampleApp' AND method_name = 'switchBranch'",
        (vid,),
    ).fetchone()
    assert loc == ("com/example/sample/SampleApp.java", 44)


def test_build_deep_index_skips_done_unless_forced(conn, tmp_path):
    apks = ApkStore(tmp_path / "apks")
    sources = tmp_path / "sources"
    _seed_analyzed_sample(conn, apks, sources, tmp_path)

    build_deep_index(conn, apks, sources, DexCallGraphExtractor())
    second = build_deep_index(conn, apks, sources, DexCallGraphExtractor())
    forced = build_deep_index(conn, apks, sources, DexCallGraphExtractor(), force=True)

    assert second.indexed == []
    assert forced.indexed == [("com.example.sample", "1.0")]


def test_build_deep_index_raises_when_requested_package_is_not_analyzed(conn, tmp_path):
    with pytest.raises(DeepIndexError, match="analyze"):
        build_deep_index(
            conn,
            ApkStore(tmp_path / "apks"),
            tmp_path / "sources",
            DexCallGraphExtractor(),
            package="com.missing.app",
        )


def test_build_deep_index_records_failure_on_bad_apk(conn, tmp_path):
    apks = ApkStore(tmp_path / "apks")
    sources = tmp_path / "sources"
    bad = tmp_path / "bad.apk"
    bad.write_bytes(b"not-a-zip")
    stored = apks.add(bad)
    conn.execute("INSERT INTO apps (package) VALUES ('com.bad.app')")
    vid = conn.execute(
        """
        INSERT INTO app_versions (package, version_name, status, apk_sha256, apk_size, apk_file)
        VALUES ('com.bad.app', '1.0', 'acquired', %s, %s, %s)
        RETURNING id
        """,
        (stored.sha256, stored.size, stored.path.name),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO analyses (version_id, status, apk_package, version_code, version_name, source_dir) VALUES (%s, 'done', 'com.bad.app', 1, '1.0', 'missing')",
        (vid,),
    )
    conn.commit()

    result = build_deep_index(conn, apks, sources, DexCallGraphExtractor())

    assert "com.bad.app" in result.failed
    assert conn.execute("SELECT status FROM deep_indexes WHERE version_id = %s", (vid,)).fetchone() == ("failed",)
