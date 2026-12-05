from app_intel.sourcetree import AppClass, split_sources


def decompiled(tmp_path, *class_files):
    root = tmp_path / "jadx" / "sources"
    for relative in class_files:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"// {relative}\n", encoding="utf-8")
    return root


def test_app_classes_are_moved_into_the_app_folder(tmp_path):
    sources = decompiled(tmp_path, "com/example/app/Main.java")

    split_sources(sources, tmp_path / "app")

    kept = tmp_path / "app" / "com" / "example" / "app" / "Main.java"
    assert kept.read_text(encoding="utf-8") == "// com/example/app/Main.java\n"


def test_library_classes_are_left_out(tmp_path):
    sources = decompiled(
        tmp_path, "com/example/app/Main.java", "okhttp3/OkHttpClient.java", "kotlin/Unit.java"
    )

    split_sources(sources, tmp_path / "app")

    kept = sorted(p.relative_to(tmp_path / "app").as_posix() for p in (tmp_path / "app").rglob("*.java"))
    assert kept == ["com/example/app/Main.java"]


def test_reports_the_app_classes_it_kept(tmp_path):
    sources = decompiled(
        tmp_path, "com/example/app/ui/Screen.java", "com/example/app/Main.java", "okio/Buffer.java"
    )

    split = split_sources(sources, tmp_path / "app")

    assert split.app_classes == [
        AppClass("com.example.app.Main", "com/example/app/Main.java"),
        AppClass("com.example.app.ui.Screen", "com/example/app/ui/Screen.java"),
    ]


def test_counts_the_classes_of_each_library_it_found(tmp_path):
    sources = decompiled(
        tmp_path,
        "com/example/app/Main.java",
        "okhttp3/OkHttpClient.java",
        "okhttp3/internal/Util.java",
        "kotlin/Unit.java",
    )

    split = split_sources(sources, tmp_path / "app")

    assert split.libraries == {"OkHttp": 2, "Kotlin standard library": 1}


def test_classes_without_a_package_count_as_app_code(tmp_path):
    # jadx writes classes from the default package into a `defpackage` folder.
    sources = decompiled(tmp_path, "defpackage/Main.java")

    split = split_sources(sources, tmp_path / "app")

    assert split.app_classes == [AppClass("defpackage.Main", "defpackage/Main.java")]
