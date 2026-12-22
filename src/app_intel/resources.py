"""Facts from an app's decoded resources."""

import xml.etree.ElementTree as ET


def parse_string_resources(xml_text: str) -> dict[str, str]:
    """The plain `<string>` entries of a res/values/strings.xml, by name."""
    root = ET.fromstring(xml_text.encode("utf-8"))
    return {
        element.get("name"): "".join(element.itertext())
        for element in root.findall("string")
        if element.get("name")
    }
