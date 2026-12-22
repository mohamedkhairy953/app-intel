from app_intel.manifest import Component, parse_manifest

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    android:versionCode="178601"
    android:versionName="8.37.3"
    package="com.example.app">
    <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="36"/>
    <uses-permission android:name="android.permission.INTERNET"/>
    <uses-permission android:name="android.permission.CAMERA"/>
    <uses-permission android:name="android.permission.INTERNET"/>
    <uses-permission-sdk-23 android:name="android.permission.READ_CONTACTS"/>
    <application android:name=".App">
        <activity android:name=".MainActivity" android:exported="true"/>
        <activity android:name="com.example.app.settings.SettingsActivity" android:exported="false"/>
        <activity-alias android:name=".Launcher" android:targetActivity=".MainActivity" android:exported="true"/>
        <service android:name=".sync.SyncService"/>
        <receiver android:name="BootReceiver" android:exported="true"/>
        <provider android:name=".data.FilesProvider" android:authorities="com.example.app.files" android:exported="false"/>
    </application>
</manifest>
"""


def test_reads_the_app_identity_and_version():
    facts = parse_manifest(MANIFEST)

    assert facts.package == "com.example.app"
    assert facts.version_code == 178601
    assert facts.version_name == "8.37.3"


def test_reads_the_sdk_levels():
    facts = parse_manifest(MANIFEST)

    assert (facts.min_sdk, facts.target_sdk) == (24, 36)


def test_sdk_levels_are_unknown_when_not_declared():
    facts = parse_manifest('<manifest package="com.example.app"/>')

    assert (facts.min_sdk, facts.target_sdk, facts.version_code) == (None, None, None)


def test_lists_each_permission_once_in_order():
    assert parse_manifest(MANIFEST).permissions == [
        "android.permission.CAMERA",
        "android.permission.INTERNET",
        "android.permission.READ_CONTACTS",
    ]


def test_lists_components_with_full_class_names():
    names = {(c.kind, c.name) for c in parse_manifest(MANIFEST).components}

    assert names == {
        ("activity", "com.example.app.MainActivity"),
        ("activity", "com.example.app.settings.SettingsActivity"),
        ("activity-alias", "com.example.app.Launcher"),
        ("service", "com.example.app.sync.SyncService"),
        ("receiver", "com.example.app.BootReceiver"),
        ("provider", "com.example.app.data.FilesProvider"),
    }


def test_records_whether_each_component_is_exported():
    components = {c.name: c for c in parse_manifest(MANIFEST).components}

    assert components["com.example.app.MainActivity"].exported is True
    assert components["com.example.app.data.FilesProvider"].exported is False
    assert components["com.example.app.sync.SyncService"] == Component(
        kind="service", name="com.example.app.sync.SyncService", exported=None
    )
