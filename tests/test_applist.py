from app_intel.applist import read_app_list


def test_reads_one_package_per_line(tmp_path):
    f = tmp_path / "apps.txt"
    f.write_text("org.thoughtcrime.securesms\ncom.example.app\n", encoding="utf-8")

    assert read_app_list(f) == ["org.thoughtcrime.securesms", "com.example.app"]


def test_ignores_blank_lines_and_comments(tmp_path):
    f = tmp_path / "apps.txt"
    f.write_text(
        "# chat apps\n\norg.thoughtcrime.securesms  # Signal\n   \ncom.example.app\n",
        encoding="utf-8",
    )

    assert read_app_list(f) == ["org.thoughtcrime.securesms", "com.example.app"]


def test_drops_duplicates_keeping_first_position(tmp_path):
    f = tmp_path / "apps.txt"
    f.write_text("com.b\ncom.a\ncom.b\n", encoding="utf-8")

    assert read_app_list(f) == ["com.b", "com.a"]
