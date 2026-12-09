import struct
import zipfile
from pathlib import Path

import pytest

from app_intel.dex import (
    DexCallGraphExtractor,
    DexParseError,
    _scan_code_item,
    extract_dex_blobs,
)

FIXTURE_DEX = Path(__file__).parent / "fixtures" / "sample.dex"


def _make_apk(tmp_path: Path, entries: dict[str, bytes], name: str = "app.apk") -> Path:
    apk = tmp_path / name
    with zipfile.ZipFile(apk, "w") as zf:
        for entry_name, blob in entries.items():
            zf.writestr(entry_name, blob)
    return apk


def test_extracts_classes_hierarchy_and_filters_libraries(tmp_path):
    apk = _make_apk(tmp_path, {"classes.dex": FIXTURE_DEX.read_bytes()})

    graph = DexCallGraphExtractor().extract(apk)
    classes = {c.class_name: c for c in graph.classes}

    assert classes["com.example.sample.SampleApp"].superclass == "com.example.sample.BaseService"
    assert classes["com.example.sample.SampleApp"].interfaces == ("com.example.sample.Greeter",)
    assert classes["com.example.sample.SampleApp"].is_app is True

    assert classes["com.example.sample.SampleApp$1"].interfaces == ("com.example.sample.Greeter",)
    assert classes["com.example.sample.SampleApp$$ExternalSyntheticLambda0"].interfaces == (
        "java.lang.Runnable",
    )
    assert classes["okhttp3.FakeClient"].is_app is False


def test_extracts_invoke_kinds_array_receivers_and_keeps_only_app_callers(tmp_path):
    apk = _make_apk(tmp_path, {"classes.dex": FIXTURE_DEX.read_bytes()})

    graph = DexCallGraphExtractor().extract(apk)
    edges = {(e.caller, e.callee): e for e in graph.edges}
    methods = {(m.class_name, m.method_name, m.descriptor): m for m in graph.methods}

    execute = ("com.example.sample.SampleApp", "execute", "()V")
    assert edges[(execute, ("com.example.sample.SampleApp$Helper", "<init>", "()V"))].invoke_kinds == ("direct",)
    assert edges[(execute, ("com.example.sample.SampleApp$Helper", "compute", "(I)I"))].invoke_kinds == ("virtual",)
    assert edges[(execute, ("com.example.sample.SampleApp", "switchBranch", "(I)I"))].invoke_kinds == ("static",)
    assert edges[(execute, ("com.example.sample.Greeter", "greet", "(Ljava/lang/String;)Ljava/lang/String;"))].invoke_kinds == ("interface",)
    assert edges[(execute, ("okhttp3.FakeClient", "fetch", "(Ljava/lang/String;)Ljava/lang/String;"))].invoke_kinds == ("virtual",)

    # Array receiver normalized & flagged as non-app.
    clone_callee = ("[Ljava/lang/String;", "clone", "()Ljava/lang/Object;")
    assert (execute, clone_callee) in edges
    assert methods[clone_callee].is_app is False

    # Super call in prefix()
    prefix = ("com.example.sample.SampleApp", "prefix", "()Ljava/lang/String;")
    assert edges[(prefix, ("com.example.sample.BaseService", "prefix", "()Ljava/lang/String;"))].invoke_kinds == ("super",)

    # Library-internal edges (FakeClient -> FakeClient.normalize / String.trim) are excluded.
    assert not any(e.caller[0] == "okhttp3.FakeClient" for e in graph.edges)
    assert ("okhttp3.FakeClient", "normalize", "(Ljava/lang/String;)Ljava/lang/String;") not in methods


def test_combines_multidex_blobs_without_duplicate_classes_or_methods():
    blob = FIXTURE_DEX.read_bytes()
    single = extract_dex_blobs([blob])
    doubled = extract_dex_blobs([blob, blob])

    assert len(doubled.classes) == len(single.classes)
    assert len(doubled.methods) == len(single.methods)
    assert len(doubled.edges) == len(single.edges)
    assert doubled.app_invoke_sites == 2 * single.app_invoke_sites


def test_missing_dex_or_bad_zip_raises_dex_parse_error(tmp_path):
    empty_apk = _make_apk(tmp_path, {"AndroidManifest.xml": b"<manifest/>"})
    with pytest.raises(DexParseError, match="No classes"):
        DexCallGraphExtractor().extract(empty_apk)

    bad_zip = tmp_path / "broken.apk"
    bad_zip.write_bytes(b"not a zip")
    with pytest.raises(DexParseError, match="Invalid APK"):
        DexCallGraphExtractor().extract(bad_zip)


def test_unused_opcode_or_cursor_mismatch_fails_loudly():
    # Minimal code_item header (16 bytes) + 1 unit of unused opcode 0x3e.
    bad_opcode = b"\x00" * 12 + struct.pack("<I", 1) + struct.pack("<H", 0x003E)
    with pytest.raises(DexParseError, match="Unknown Dalvik opcode 0x3e"):
        _scan_code_item(bad_opcode, 0, ("com.example.A", "m", "()V"), [], [], {})

    # const-wide (0x18, width 5) inside a 2-unit code_item -> ends at 5 != 2.
    overrun = b"\x00" * 12 + struct.pack("<I", 2) + struct.pack("<2H", 0x0018, 0x0000)
    with pytest.raises(DexParseError, match="Instruction cursor mismatch"):
        _scan_code_item(overrun, 0, ("com.example.A", "m", "()V"), [], [], {})
