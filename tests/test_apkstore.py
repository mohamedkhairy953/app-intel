import hashlib

from app_intel.apkstore import ApkStore


def incoming_file(tmp_path, content=b"fake apk bytes", name="com.example.app.apk"):
    incoming = tmp_path / "incoming"
    incoming.mkdir(exist_ok=True)
    path = incoming / name
    path.write_bytes(content)
    return path


def test_files_are_stored_under_their_sha256(tmp_path):
    content = b"fake apk bytes"
    sha = hashlib.sha256(content).hexdigest()
    store = ApkStore(tmp_path / "apks")

    stored = store.add(incoming_file(tmp_path, content))

    assert stored.sha256 == sha
    assert stored.path == tmp_path / "apks" / sha[:2] / f"{sha}.apk"
    assert stored.path.read_bytes() == content


def test_reports_the_file_size(tmp_path):
    store = ApkStore(tmp_path / "apks")

    stored = store.add(incoming_file(tmp_path, b"12345"))

    assert stored.size == 5


def test_the_incoming_file_is_moved_not_copied(tmp_path):
    source = incoming_file(tmp_path)

    ApkStore(tmp_path / "apks").add(source)

    assert not source.exists()


def test_the_same_content_is_stored_once(tmp_path):
    store = ApkStore(tmp_path / "apks")
    first = store.add(incoming_file(tmp_path, b"same", "a.apk"))

    second = store.add(incoming_file(tmp_path, b"same", "b.apk"))

    assert second.path == first.path
    assert len(list((tmp_path / "apks").rglob("*.apk"))) == 1
    assert not (tmp_path / "incoming" / "b.apk").exists()


def test_a_stored_file_can_be_found_again_by_its_name(tmp_path):
    store = ApkStore(tmp_path / "apks")
    stored = store.add(incoming_file(tmp_path))

    assert store.path_for(stored.path.name) == stored.path


def test_bundles_keep_their_own_extension(tmp_path):
    store = ApkStore(tmp_path / "apks")

    stored = store.add(incoming_file(tmp_path, b"bundle", "com.example.app.xapk"))

    assert stored.path.suffix == ".xapk"
