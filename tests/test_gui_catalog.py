from app_intel import db


def test_lists_only_finished_analyses_newest_first(conn, seed_version):
    seed_version(package="com.example.demo", version_name="1.0", version_code=10, sha="aaa1111111111111")
    seed_version(package="com.example.demo", version_name="2.0", version_code=20, sha="bbb2222222222222")
    seed_version(package="com.example.demo", version_name="3.0", version_code=30, sha="ccc3333333333333", analyzed=False)
    seed_version(package="com.other.app", version_name="5.1", version_code=51, sha="ddd4444444444444")

    assert db.list_analyzed_versions(conn) == {
        "com.example.demo": ["2.0", "1.0"],
        "com.other.app": ["5.1"],
    }


def test_empty_database_gives_empty_catalog(conn):
    assert db.list_analyzed_versions(conn) == {}
