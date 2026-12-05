"""Facts from a decoded AndroidManifest.xml."""

import xml.etree.ElementTree as ET
from dataclasses import dataclass

_ANDROID = "{http://schemas.android.com/apk/res/android}"
_COMPONENT_KINDS = ("activity", "activity-alias", "service", "receiver", "provider")
_PERMISSION_TAGS = ("uses-permission", "uses-permission-sdk-23")


@dataclass(frozen=True)
class Component:
    kind: str
    name: str
    exported: bool | None  # None: the manifest does not say


@dataclass(frozen=True)
class ManifestFacts:
    package: str
    version_code: int | None
    version_name: str | None
    min_sdk: int | None
    target_sdk: int | None
    permissions: list[str]
    components: list[Component]


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _class_name(name: str, package: str) -> str:
    """Manifest class names may be relative to the app's package."""
    if name.startswith("."):
        return package + name
    if "." not in name:
        return f"{package}.{name}"
    return name


def parse_manifest(xml_text: str) -> ManifestFacts:
    root = ET.fromstring(xml_text.encode("utf-8"))
    package = root.get("package", "")
    uses_sdk = root.find("uses-sdk")

    permissions = {
        element.get(f"{_ANDROID}name")
        for tag in _PERMISSION_TAGS
        for element in root.iter(tag)
        if element.get(f"{_ANDROID}name")
    }

    components = []
    for kind in _COMPONENT_KINDS:
        for element in root.iter(kind):
            name = element.get(f"{_ANDROID}name")
            if not name:
                continue
            exported = element.get(f"{_ANDROID}exported")
            components.append(
                Component(
                    kind=kind,
                    name=_class_name(name, package),
                    exported=None if exported is None else exported == "true",
                )
            )

    return ManifestFacts(
        package=package,
        version_code=_int(root.get(f"{_ANDROID}versionCode")),
        version_name=root.get(f"{_ANDROID}versionName"),
        min_sdk=_int(uses_sdk.get(f"{_ANDROID}minSdkVersion")) if uses_sdk is not None else None,
        target_sdk=_int(uses_sdk.get(f"{_ANDROID}targetSdkVersion")) if uses_sdk is not None else None,
        permissions=sorted(permissions),
        components=components,
    )
