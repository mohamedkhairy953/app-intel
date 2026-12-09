from app_intel.dex import DexMethod
from app_intel.javalines import map_method_locations, resolve_from_class


def test_resolve_from_class_handles_dotted_and_dollar_names():
    dex_classes = {
        "com.example.Outer$initializeComposer$2",
        "com.example.Outer$$ExternalSyntheticLambda0",
    }

    assert (
        resolve_from_class("com.example.Outer.initializeComposer.2", dex_classes)
        == "com.example.Outer$initializeComposer$2"
    )
    assert (
        resolve_from_class("com.example.Outer$$ExternalSyntheticLambda0", dex_classes)
        == "com.example.Outer$$ExternalSyntheticLambda0"
    )


def test_maps_methods_overloads_constructors_and_static_init(tmp_path):
    java = (
        "package com.example;\n"
        "public class Sample {\n"
        "    static {\n"
        "        System.loadLibrary(\"x\");\n"
        "    }\n"
        "    public Sample(String name) {}\n"
        "    @Deprecated\n"
        "    public int foo(int a) {\n"
        "        return a;\n"
        "    }\n"
        "    public int foo(String s) {\n"
        "        return s.length();\n"
        "    }\n"
        "    public void varargs(int[] ids, String... tags) {}\n"
        "    public static class Inner {\n"
        "        public void bar() {}\n"
        "    }\n"
        "}\n"
    )
    rel = "com/example/Sample.java"
    (tmp_path / "com" / "example").mkdir(parents=True)
    (tmp_path / rel).write_text(java, encoding="utf-8")

    methods = [
        DexMethod("com.example.Sample", "<clinit>", "()V", True, True),
        DexMethod("com.example.Sample", "<init>", "(Ljava/lang/String;)V", True, True),
        DexMethod("com.example.Sample", "foo", "(I)I", True, True),
        DexMethod("com.example.Sample", "foo", "(Ljava/lang/String;)I", True, True),
        DexMethod("com.example.Sample", "varargs", "([I[Ljava/lang/String;)V", True, True),
        DexMethod("com.example.Sample$Inner", "bar", "()V", True, True),
        DexMethod("com.example.Sample$Synthetic", "missing", "()V", True, True),
        DexMethod("android.util.Log", "i", "(Ljava/lang/String;Ljava/lang/String;)I", False, False),
    ]
    dex_classes = {"com.example.Sample", "com.example.Sample$Inner", "com.example.Sample$Synthetic"}

    locs = map_method_locations(tmp_path, methods, dex_classes)

    assert locs[("com.example.Sample", "<clinit>", "()V")].line == 3
    assert locs[("com.example.Sample", "<init>", "(Ljava/lang/String;)V")].line == 6
    assert locs[("com.example.Sample", "foo", "(I)I")].line == 8
    assert locs[("com.example.Sample", "foo", "(Ljava/lang/String;)I")].line == 11
    assert locs[("com.example.Sample", "varargs", "([I[Ljava/lang/String;)V")].line == 14
    assert locs[("com.example.Sample$Inner", "bar", "()V")].line == 16
    # Unmatched synthetic method still falls back to enclosing file with line=None.
    assert (locs[("com.example.Sample$Synthetic", "missing", "()V")].file, locs[("com.example.Sample$Synthetic", "missing", "()V")].line) == (rel, None)
    # Non-app methods stay unmapped.
    assert locs[("android.util.Log", "i", "(Ljava/lang/String;Ljava/lang/String;)I")].file is None


def test_recovers_jadx_renamed_methods_classes_and_ignores_field_renames(tmp_path):
    java = (
        "package com.example;\n"
        "public class Host {\n"
        "    /* JADX INFO: renamed from: Companion, reason: from kotlin metadata */\n"
        "    public static final Object INSTANCE = new Object();\n"
        "\n"
        "    /* JADX INFO: renamed from: readChunk-pVg5ArA, reason: not valid java name */\n"
        "    public int m1945readChunkpVg5ArA() {\n"
        "        Runnable r = new Runnable() { // from class: com.example.Host.init.2\n"
        "            @Override\n"
        "            public void run() {}\n"
        "        };\n"
        "        return 1;\n"
        "    }\n"
        "\n"
        "    /* JADX INFO: renamed from: com.example.Host$launch$1, reason: invalid class name */\n"
        "    public static final class AnonymousClass1 {\n"
        "        public void invoke() {}\n"
        "    }\n"
        "\n"
        "    public void afterField() {}\n"
        "}\n"
    )
    rel = "com/example/Host.java"
    (tmp_path / "com" / "example").mkdir(parents=True)
    (tmp_path / rel).write_text(java, encoding="utf-8")

    dex_classes = {
        "com.example.Host",
        "com.example.Host$init$2",
        "com.example.Host$launch$1",
    }
    methods = [
        DexMethod("com.example.Host", "readChunk-pVg5ArA", "()I", True, True),
        DexMethod("com.example.Host$init$2", "<init>", "()V", True, True),
        DexMethod("com.example.Host$init$2", "run", "()V", True, True),
        DexMethod("com.example.Host$launch$1", "invoke", "()V", True, True),
        DexMethod("com.example.Host", "afterField", "()V", True, True),
    ]

    locs = map_method_locations(tmp_path, methods, dex_classes)

    assert locs[("com.example.Host", "readChunk-pVg5ArA", "()I")].line == 7
    assert locs[("com.example.Host$init$2", "<init>", "()V")].line == 8
    assert locs[("com.example.Host$init$2", "run", "()V")].line == 10
    assert locs[("com.example.Host$launch$1", "invoke", "()V")].line == 17
    assert locs[("com.example.Host", "afterField", "()V")].line == 20


def test_kotlin_metadata_inner_enum_and_inlined_init_clinit(tmp_path):
    java = (
        "package com.example;\n"
        "@Metadata(d1 = {\"(I)V\"}, d2 = {\"L\", \"\"}, k = 1, mv = {2, 2, 0}, xi = 48)\n"
        "public final class KotlinModel {\n"
        "    public static final String TAG = \"Model\";\n"
        "    /* JADX INFO: renamed from: component1, reason: from getter */\n"
        "    public final String getName() { return \"x\"; }\n"
        "    public final String getName() { return \"real\"; }\n"
        "    /* JADX INFO: renamed from: measure-3p2s80s */\n"
        "    public final int mo137measure(int a) {\n"
        "        Runnable r = new Runnable() { // from class: com.example.KotlinModel.1\n"
        "            public void run() {}\n"
        "        };\n"
        "        return a;\n"
        "    }\n"
        "    /* JADX INFO: renamed from: disconnectWrapper, reason: merged with bridge method */\n"
        "    public abstract void lambda$disconnect$1(long j);\n"
        "    public final class Inner {\n"
        "        public Inner(int x) {}\n"
        "    }\n"
        "    public enum Kind {\n"
        "        A(\"a\");\n"
        "        Kind(String s) {}\n"
        "    }\n"
        "}\n"
    )
    (tmp_path / "com" / "example").mkdir(parents=True)
    (tmp_path / "com" / "example" / "KotlinModel.java").write_text(java, encoding="utf-8")

    dex_classes = {
        "com.example.KotlinModel",
        "com.example.KotlinModel$1",
        "com.example.KotlinModel$Inner",
        "com.example.KotlinModel$Kind",
    }
    methods = [
        DexMethod("com.example.KotlinModel", "<init>", "()V", True, True),
        DexMethod("com.example.KotlinModel", "<clinit>", "()V", True, True),
        DexMethod("com.example.KotlinModel", "component1", "()Ljava/lang/String;", True, True),
        DexMethod("com.example.KotlinModel", "getName", "()Ljava/lang/String;", True, True),
        DexMethod("com.example.KotlinModel", "measure-3p2s80s", "(I)I", True, True),
        DexMethod("com.example.KotlinModel$1", "<init>", "(Lcom/example/KotlinModel;I)V", True, True),
        DexMethod("com.example.KotlinModel", "disconnectWrapper", "(J)V", True, True),
        DexMethod("com.example.KotlinModel", "lambda$disconnect$1", "(J)V", True, True),
        DexMethod("com.example.KotlinModel$Inner", "<init>", "(Lcom/example/KotlinModel;I)V", True, True),
        DexMethod("com.example.KotlinModel$Kind", "<init>", "(Ljava/lang/String;ILjava/lang/String;)V", True, True),
        DexMethod("com.example.KotlinModel$Kind", "values", "()[Lcom/example/KotlinModel$Kind;", True, True),
        DexMethod("com.example.KotlinModel$Kind", "valueOf", "(Ljava/lang/String;)Lcom/example/KotlinModel$Kind;", True, True),
    ]

    locs = map_method_locations(tmp_path, methods, dex_classes)

    assert locs[("com.example.KotlinModel", "<init>", "()V")].line == 3
    assert locs[("com.example.KotlinModel", "<clinit>", "()V")].line == 4
    assert locs[("com.example.KotlinModel", "component1", "()Ljava/lang/String;")].line == 6
    assert locs[("com.example.KotlinModel", "getName", "()Ljava/lang/String;")].line == 7
    assert locs[("com.example.KotlinModel", "measure-3p2s80s", "(I)I")].line == 9
    assert locs[("com.example.KotlinModel$1", "<init>", "(Lcom/example/KotlinModel;I)V")].line == 10
    assert locs[("com.example.KotlinModel", "disconnectWrapper", "(J)V")].line == 16
    assert locs[("com.example.KotlinModel", "lambda$disconnect$1", "(J)V")].line == 16
    assert locs[("com.example.KotlinModel$Inner", "<init>", "(Lcom/example/KotlinModel;I)V")].line == 18
    assert locs[("com.example.KotlinModel$Kind", "<init>", "(Ljava/lang/String;ILjava/lang/String;)V")].line == 22
    assert locs[("com.example.KotlinModel$Kind", "values", "()[Lcom/example/KotlinModel$Kind;")].line == 20
    assert locs[("com.example.KotlinModel$Kind", "valueOf", "(Ljava/lang/String;)Lcom/example/KotlinModel$Kind;")].line == 20


def test_maps_r8_defpackage_classes_keyword_renames_and_return_type_overloads(tmp_path):
    (tmp_path / "defpackage").mkdir()
    (tmp_path / "defpackage" / "aa.java").write_text(
        "package defpackage;\n"
        "public final class aa {\n"
        "    public aa(Throwable th) {}\n"
        "    public void b() {\n"
        "        Runnable r = new Runnable() { // from class: aub\n"
        "            public void run() {}\n"
        "        };\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "defpackage" / "C0001if.java").write_text(
        "package defpackage;\n"
        "/* JADX INFO: renamed from: if, reason: invalid class name */\n"
        "public final class C0001if {\n"
        "    public int a() { return 1; }\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "defpackage" / "a$$ExternalSyntheticApiModelOutline0.java").write_text(
        "package defpackage;\n"
        "public final /* synthetic */ class a$$ExternalSyntheticApiModelOutline0 {\n"
        "    public static /* bridge */ /* synthetic */ IDNA.Error m(Object obj) { return null; }\n"
        "    /* JADX INFO: renamed from: m, reason: collision with other method in class */\n"
        "    public static /* bridge */ /* synthetic */ LocaleList m3m(Object obj) { return null; }\n"
        "    /* JADX INFO: renamed from: m, reason: collision with other method in class */\n"
        "    public static /* bridge */ /* synthetic */ Consumer m12m(Object obj) { return null; }\n"
        "}\n",
        encoding="utf-8",
    )

    dex_classes = {"aa", "aub", "if", "a$$ExternalSyntheticApiModelOutline0"}
    assert resolve_from_class("defpackage.aub", dex_classes) == "aub"

    methods = [
        DexMethod("aa", "<init>", "(Ljava/lang/Throwable;)V", True, True),
        DexMethod("aa", "b", "()V", True, True),
        DexMethod("aub", "<init>", "(Laa;)V", True, True),
        DexMethod("aub", "run", "()V", True, True),
        DexMethod("if", "a", "()I", True, True),
        DexMethod("a$$ExternalSyntheticApiModelOutline0", "m", "(Ljava/lang/Object;)Landroid/icu/text/IDNA$Error;", True, True),
        DexMethod("a$$ExternalSyntheticApiModelOutline0", "m", "(Ljava/lang/Object;)Landroid/os/LocaleList;", True, True),
        DexMethod("a$$ExternalSyntheticApiModelOutline0", "m", "(Ljava/lang/Object;)Ljava/util/function/Consumer;", True, True),
    ]

    locs = map_method_locations(
        tmp_path,
        methods,
        dex_classes,
        class_files={"defpackage.aa": "defpackage/aa.java"},
    )

    assert (locs[("aa", "<init>", "(Ljava/lang/Throwable;)V")].file, locs[("aa", "<init>", "(Ljava/lang/Throwable;)V")].line) == ("defpackage/aa.java", 3)
    assert locs[("aa", "b", "()V")].line == 4
    assert (locs[("aub", "<init>", "(Laa;)V")].file, locs[("aub", "<init>", "(Laa;)V")].line) == ("defpackage/aa.java", 5)
    assert locs[("aub", "run", "()V")].line == 6
    assert (locs[("if", "a", "()I")].file, locs[("if", "a", "()I")].line) == ("defpackage/C0001if.java", 4)
    assert locs[("a$$ExternalSyntheticApiModelOutline0", "m", "(Ljava/lang/Object;)Landroid/icu/text/IDNA$Error;")].line == 3
    assert locs[("a$$ExternalSyntheticApiModelOutline0", "m", "(Ljava/lang/Object;)Landroid/os/LocaleList;")].line == 5
    assert locs[("a$$ExternalSyntheticApiModelOutline0", "m", "(Ljava/lang/Object;)Ljava/util/function/Consumer;")].line == 7
