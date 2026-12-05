from app_intel.resources import parse_string_resources

STRINGS = """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">Signal</string>
    <string name="welcome">Hello <b>world</b>, %1$s</string>
    <string name="empty"></string>
    <plurals name="messages"><item quantity="one">%d message</item></plurals>
    <string-array name="themes"><item>Light</item></string-array>
</resources>
"""


def test_reads_string_resources_by_name():
    assert parse_string_resources(STRINGS)["app_name"] == "Signal"


def test_keeps_the_text_of_strings_that_contain_markup():
    assert parse_string_resources(STRINGS)["welcome"] == "Hello world, %1$s"


def test_an_empty_string_stays_empty():
    assert parse_string_resources(STRINGS)["empty"] == ""


def test_only_plain_strings_are_read():
    assert set(parse_string_resources(STRINGS)) == {"app_name", "welcome", "empty"}
