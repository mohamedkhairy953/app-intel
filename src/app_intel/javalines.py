"""Map DEX methods to 1-indexed `file:line` locations in jadx-decompiled Java sources."""

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from app_intel.dex import DexMethod, MethodKey

_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;", re.MULTILINE)
_RENAMED_FROM_RE = re.compile(r"/\*\s*JADX INFO:\s*renamed from:\s*([^,\n*]+?)\s*(?:,|\*/)")
_FROM_CLASS_RE = re.compile(r"//\s*from class:\s*(\S+)")
_CLASS_HEADER_RE = re.compile(
    r"(?:^|[\s>}])(@?interface|class|enum|record)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)
_ENUM_IMPLICIT_METHODS = frozenset({"values", "valueOf", "$values"})
_STATIC_WORD_RE = re.compile(r"\bstatic\b")
_MODIFIERS = frozenset(
    {
        "public",
        "protected",
        "private",
        "static",
        "final",
        "abstract",
        "synchronized",
        "native",
        "strictfp",
        "default",
        "transient",
        "volatile",
    }
)


@dataclass(frozen=True)
class SourceLocation:
    file: str | None
    line: int | None


@dataclass
class _Scope:
    kind: str  # "class", "method", "block"
    dex_class: str | None = None
    java_name: str | None = None


def resolve_from_class(raw: str, dex_classes: set[str]) -> str:
    """Resolve a jadx `// from class:` name against known DEX class names."""
    if raw in dex_classes:
        return raw
    candidates = [raw]
    if raw.startswith("defpackage."):
        stripped = raw.removeprefix("defpackage.")
        if stripped in dex_classes:
            return stripped
        candidates.append(stripped)
    for base in candidates:
        candidate = base
        while "." in candidate:
            head, _, tail = candidate.rpartition(".")
            candidate = f"{head}${tail}"
            if candidate in dex_classes:
                return candidate
    return raw


_PRIM_TYPES = {
    "V": "void",
    "Z": "boolean",
    "B": "byte",
    "S": "short",
    "C": "char",
    "I": "int",
    "J": "long",
    "F": "float",
    "D": "double",
}


def _parse_descriptor_type(desc: str, idx: int) -> tuple[str | None, int]:
    n = len(desc)
    dims = 0
    while idx < n and desc[idx] == "[":
        dims += 1
        idx += 1
    if idx >= n:
        return None, n
    ch = desc[idx]
    if ch in _PRIM_TYPES:
        return _PRIM_TYPES[ch] + "[]" * dims, idx + 1
    if ch == "L":
        end = desc.index(";", idx)
        internal = desc[idx + 1 : end]
        simple = internal.rsplit("/", 1)[-1].rsplit("$", 1)[-1]
        return simple + "[]" * dims, end + 1
    return None, idx + 1


def descriptor_param_types(descriptor: str) -> tuple[str, ...]:
    """Extract simple Java parameter type names from a JVM/DEX method descriptor."""
    if not descriptor.startswith("(") or ")" not in descriptor:
        return ()
    params_part = descriptor[1 : descriptor.index(")")]
    result: list[str] = []
    idx = 0
    n = len(params_part)
    while idx < n:
        parsed, idx = _parse_descriptor_type(params_part, idx)
        if parsed is not None:
            result.append(parsed)
    return tuple(result)


def descriptor_return_type(descriptor: str) -> str:
    """Extract simple Java return type name from a JVM/DEX method descriptor."""
    if ")" not in descriptor:
        return ""
    ret_part = descriptor[descriptor.index(")") + 1 :]
    if not ret_part:
        return ""
    parsed, _ = _parse_descriptor_type(ret_part, 0)
    return parsed or ""


def resolve_class_file(
    class_name: str,
    file_by_class: dict[str, str],
) -> str | None:
    """Find the `.java` file for `class_name`, stripping `$` inner-class suffixes."""
    if class_name in file_by_class:
        return file_by_class[class_name]
    candidate = class_name
    while "$" in candidate:
        candidate = candidate.rpartition("$")[0]
        if candidate in file_by_class:
            return file_by_class[candidate]
    return None


def map_method_locations(
    source_dir: Path,
    methods: Iterable[DexMethod],
    dex_classes: set[str],
    class_files: dict[str, str] | None = None,
) -> dict[MethodKey, SourceLocation]:
    """Scan Java files in `source_dir` and map each app DEX method to `(file, line)`."""
    source_dir = Path(source_dir)
    # jadx places default-package DEX classes under `defpackage/` with `package defpackage;`.
    strip_defpackage = not any(c.startswith("defpackage.") for c in dex_classes)

    exact_with_ret: dict[tuple[str, str, tuple[str, ...], str], tuple[str, int]] = {}
    exact_lines: dict[tuple[str, str, tuple[str, ...]], tuple[str, int]] = {}
    arity_lines: dict[tuple[str, str, int], list[tuple[tuple[str, ...], str, str, int]]] = defaultdict(list)
    alias_with_ret: dict[tuple[str, str, tuple[str, ...], str], tuple[str, int]] = {}
    alias_exact: dict[tuple[str, str, tuple[str, ...]], tuple[str, int]] = {}
    alias_arity: dict[tuple[str, str, int], list[tuple[tuple[str, ...], str, str, int]]] = defaultdict(list)
    file_by_class: dict[str, str] = {}
    if class_files:
        for cls_name, rel_file in class_files.items():
            file_by_class[cls_name] = rel_file
            if strip_defpackage and cls_name.startswith("defpackage."):
                file_by_class.setdefault(cls_name.removeprefix("defpackage."), rel_file)
    class_decl_lines: dict[str, tuple[str, int]] = {}
    static_field_lines: dict[str, tuple[str, int]] = {}
    class_init_lines: dict[str, list[tuple[str, int]]] = defaultdict(list)
    anon_classes: set[str] = set()
    enum_classes: set[str] = set()

    if source_dir.is_dir():
        java_files = sorted(
            source_dir.rglob("*.java"),
            key=lambda p: p.relative_to(source_dir).as_posix(),
        )
        for path in java_files:
            rel = path.relative_to(source_dir).as_posix()
            parts = path.relative_to(source_dir).with_suffix("").parts
            if strip_defpackage and parts and parts[0] == "defpackage":
                top_class = ".".join(parts[1:])
            else:
                top_class = ".".join(parts)
            file_by_class.setdefault(top_class, rel)
            text = path.read_text(encoding="utf-8", errors="replace")
            _scan_java_file(
                text,
                rel,
                dex_classes,
                strip_defpackage,
                file_by_class,
                exact_with_ret,
                exact_lines,
                arity_lines,
                alias_with_ret,
                alias_exact,
                alias_arity,
                class_decl_lines,
                static_field_lines,
                class_init_lines,
                anon_classes,
                enum_classes,
            )

    locations: dict[MethodKey, SourceLocation] = {}
    for m in methods:
        key = (m.class_name, m.method_name, m.descriptor)
        if not m.is_app:
            locations[key] = SourceLocation(None, None)
            continue

        param_types = descriptor_param_types(m.descriptor)
        return_type = descriptor_return_type(m.descriptor)
        hit = _lookup_method_line(
            m.class_name,
            m.method_name,
            param_types,
            return_type,
            exact_with_ret,
            exact_lines,
            arity_lines,
        )
        if hit is None:
            hit = _lookup_method_line(
                m.class_name,
                m.method_name,
                param_types,
                return_type,
                alias_with_ret,
                alias_exact,
                alias_arity,
            )
        if hit is not None:
            locations[key] = SourceLocation(hit[0], hit[1])
            continue

        if m.method_name == "<init>":
            # Non-static inner classes have a synthetic enclosing `this` as param 0 in DEX
            # that jadx omits from the Java constructor signature.
            if "$" in m.class_name and len(param_types) >= 1:
                hit = _lookup_method_line(
                    m.class_name,
                    "<init>",
                    param_types[1:],
                    "void",
                    exact_with_ret,
                    exact_lines,
                    arity_lines,
                )
            # Enum constructors have synthetic `(String name, int ordinal)` leading params in DEX.
            if hit is None and len(param_types) >= 2 and param_types[:2] == ("String", "int"):
                hit = _lookup_method_line(
                    m.class_name,
                    "<init>",
                    param_types[2:],
                    "void",
                    exact_with_ret,
                    exact_lines,
                    arity_lines,
                )
            # Inline anonymous/lambda classes capture outer/local variables in DEX `<init>`;
            # map directly to the `{ // from class:` creation line.
            if hit is None and m.class_name in anon_classes:
                hit = class_decl_lines.get(m.class_name)
            # Local/inner classes with captured locals or implicit default constructors.
            if hit is None:
                inits = class_init_lines.get(m.class_name)
                if inits and len(inits) == 1:
                    hit = inits[0]
                elif not inits:
                    hit = class_decl_lines.get(m.class_name)
            if hit is not None:
                locations[key] = SourceLocation(hit[0], hit[1])
                continue

        if m.method_name == "<clinit>":
            # jadx inlines `<clinit>` into static field initializers or enum constants.
            hit = static_field_lines.get(m.class_name) or class_decl_lines.get(m.class_name)
            if hit is not None:
                locations[key] = SourceLocation(hit[0], hit[1])
                continue

        if m.method_name in _ENUM_IMPLICIT_METHODS and m.class_name in enum_classes:
            hit = class_decl_lines.get(m.class_name)
            if hit is not None:
                locations[key] = SourceLocation(hit[0], hit[1])
                continue

        locations[key] = SourceLocation(resolve_class_file(m.class_name, file_by_class), None)
    return locations


def _lookup_method_line(
    class_name: str,
    method_name: str,
    param_types: tuple[str, ...],
    return_type: str,
    exact_with_ret: dict[tuple[str, str, tuple[str, ...], str], tuple[str, int]],
    exact_lines: dict[tuple[str, str, tuple[str, ...]], tuple[str, int]],
    arity_lines: dict[tuple[str, str, int], list[tuple[tuple[str, ...], str, str, int]]],
) -> tuple[str, int] | None:
    if return_type:
        hit = exact_with_ret.get((class_name, method_name, param_types, return_type))
        if hit is not None:
            return hit

    hit = exact_lines.get((class_name, method_name, param_types))
    if hit is not None:
        return hit

    candidates = arity_lines.get((class_name, method_name, len(param_types)))
    if not candidates:
        return None
    if len(candidates) == 1:
        _, _, file_path, line_num = candidates[0]
        return file_path, line_num
    # Multiple same-arity overloads: pick best type overlap (handles erased generics & return overloads).
    best = max(
        candidates,
        key=lambda item: sum(a == b for a, b in zip(item[0], param_types))
        + (1 if return_type and item[1] == return_type else 0),
    )
    return best[2], best[3]


_TOKEN_RE = re.compile(
    r'"(?:\\.|[^"\\\n])*"'
    r"|'(?:\\.|[^'\\\n])*'"
    r"|//[^\n]*"
    r"|/\*[\s\S]*?\*/"
    r"|@(?!interface\b)[A-Za-z_$][A-Za-z0-9_$.]*"
    r"|[{}]"
    r"|;"
)

_ANN_ARG_RE = re.compile(
    r'"(?:\\.|[^"\\\n])*"'
    r"|'(?:\\.|[^'\\\n])*'"
    r"|//[^\n]*"
    r"|/\*[\s\S]*?\*/"
    r"|[()]"
)


def _skip_paren_group(text: str, open_pos: int) -> int:
    """Return index immediately after the `)` matching `text[open_pos] == '('`."""
    depth = 1
    for m in _ANN_ARG_RE.finditer(text, open_pos + 1):
        tok = m.group()
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
            if depth == 0:
                return m.end()
    return len(text)


def _scan_java_file(
    text: str,
    rel_path: str,
    dex_classes: set[str],
    strip_defpackage: bool,
    file_by_class: dict[str, str],
    exact_with_ret: dict[tuple[str, str, tuple[str, ...], str], tuple[str, int]],
    exact_lines: dict[tuple[str, str, tuple[str, ...]], tuple[str, int]],
    arity_lines: dict[tuple[str, str, int], list[tuple[tuple[str, ...], str, str, int]]],
    alias_with_ret: dict[tuple[str, str, tuple[str, ...], str], tuple[str, int]],
    alias_exact: dict[tuple[str, str, tuple[str, ...]], tuple[str, int]],
    alias_arity: dict[tuple[str, str, int], list[tuple[tuple[str, ...], str, str, int]]],
    class_decl_lines: dict[str, tuple[str, int]],
    static_field_lines: dict[str, tuple[str, int]],
    class_init_lines: dict[str, list[tuple[str, int]]],
    anon_classes: set[str],
    enum_classes: set[str],
) -> None:
    pkg_match = _PACKAGE_RE.search(text)
    package = pkg_match.group(1) if pkg_match else ""
    if strip_defpackage and package == "defpackage":
        package = ""

    scopes: list[_Scope] = []
    header_parts: list[str] = []
    header_start_line: int | None = None
    pending_renamed: str | None = None
    line = 1
    pos = 0

    def current_class_scope() -> _Scope | None:
        for sc in reversed(scopes):
            if sc.kind == "class":
                return sc
            if sc.kind == "method":
                return None
        return None

    def append_chunk(chunk: str, chunk_start_line: int) -> None:
        nonlocal header_start_line
        if not chunk:
            return
        if header_start_line is None:
            stripped = chunk.lstrip()
            if not stripped:
                return
            leading_ws = len(chunk) - len(stripped)
            header_start_line = chunk_start_line + chunk[:leading_ws].count("\n")
            header_parts.append(stripped)
        else:
            header_parts.append(chunk)

    def flush_header() -> tuple[str, int]:
        nonlocal header_start_line
        start_line = header_start_line if header_start_line is not None else line
        header = "".join(header_parts)
        header_parts.clear()
        header_start_line = None
        return header, start_line

    def record_method(
        dex_cls: str,
        m_name: str,
        alias_name: str | None,
        p_types: tuple[str, ...],
        ret_type: str,
        sig_line: int,
    ) -> None:
        if ret_type:
            exact_with_ret.setdefault((dex_cls, m_name, p_types, ret_type), (rel_path, sig_line))
        exact_lines.setdefault((dex_cls, m_name, p_types), (rel_path, sig_line))
        arity_lines[(dex_cls, m_name, len(p_types))].append((p_types, ret_type, rel_path, sig_line))
        if alias_name and alias_name != m_name:
            if ret_type:
                alias_with_ret.setdefault((dex_cls, alias_name, p_types, ret_type), (rel_path, sig_line))
            alias_exact.setdefault((dex_cls, alias_name, p_types), (rel_path, sig_line))
            alias_arity[(dex_cls, alias_name, len(p_types))].append((p_types, ret_type, rel_path, sig_line))

    n_text = len(text)
    for match in _TOKEN_RE.finditer(text):
        m_start, m_end = match.span()
        if m_start < pos:
            continue
        gap = text[pos:m_start]
        append_chunk(gap, line)
        line += gap.count("\n")
        tok = match.group()
        tok_line = line
        line += tok.count("\n")
        pos = m_end

        first = tok[0]
        if first == "@":
            j = m_end
            while j < n_text and text[j] in " \t":
                j += 1
            if j < n_text and text[j] == "(":
                end_pos = _skip_paren_group(text, j)
                line += text[m_end:end_pos].count("\n")
                pos = end_pos
            continue

        if first == '"' or first == "'":
            append_chunk(" ", tok_line)
            continue

        if tok.startswith("//"):
            continue

        if tok.startswith("/*"):
            m_ren = _RENAMED_FROM_RE.search(tok)
            if m_ren:
                pending_renamed = m_ren.group(1).strip()
            continue

        if tok == "{":
            eol = text.find("\n", m_end)
            if eol == -1:
                eol = n_text
            m_from = _FROM_CLASS_RE.search(text[m_end:eol])
            header, start_line = flush_header()

            if m_from:
                anon_dex = resolve_from_class(m_from.group(1), dex_classes)
                file_by_class.setdefault(anon_dex, rel_path)
                anon_classes.add(anon_dex)
                class_decl_lines.setdefault(anon_dex, (rel_path, tok_line))
                exact_with_ret.setdefault((anon_dex, "<init>", (), "void"), (rel_path, tok_line))
                exact_lines.setdefault((anon_dex, "<init>", ()), (rel_path, tok_line))
                arity_lines[(anon_dex, "<init>", 0)].append(((), "void", rel_path, tok_line))
                scopes.append(
                    _Scope("class", dex_class=anon_dex, java_name=anon_dex.rsplit("$", 1)[-1])
                )
                pending_renamed = None
            else:
                cls_scope = current_class_scope()
                cls_match = (
                    _CLASS_HEADER_RE.search(header)
                    if (cls_scope is not None or not scopes)
                    else None
                )
                if cls_match and "=" not in header and "new " not in header:
                    cls_kind = cls_match.group(1)
                    java_cls_name = cls_match.group(2)
                    if pending_renamed:
                        if "." in pending_renamed or "$" in pending_renamed:
                            dex_cls = resolve_from_class(pending_renamed, dex_classes)
                        elif cls_scope is not None:
                            dex_cls = f"{cls_scope.dex_class}${pending_renamed}"
                        else:
                            dex_cls = f"{package}.{pending_renamed}" if package else pending_renamed
                    elif cls_scope is not None:
                        dex_cls = f"{cls_scope.dex_class}${java_cls_name}"
                    else:
                        dex_cls = f"{package}.{java_cls_name}" if package else java_cls_name
                    file_by_class.setdefault(dex_cls, rel_path)
                    decl_line = start_line + header[: cls_match.start()].count("\n")
                    class_decl_lines.setdefault(dex_cls, (rel_path, decl_line))
                    if cls_kind == "enum":
                        enum_classes.add(dex_cls)
                    scopes.append(_Scope("class", dex_class=dex_cls, java_name=java_cls_name))
                    pending_renamed = None
                elif cls_scope is not None:
                    method_sig = _parse_method_header(
                        header, cls_scope.java_name or "", pending_renamed
                    )
                    if method_sig is not None:
                        m_name, alias_name, p_types, ret_type, offset_lines = method_sig
                        sig_line = start_line + offset_lines
                        assert cls_scope.dex_class is not None
                        record_method(
                            cls_scope.dex_class, m_name, alias_name, p_types, ret_type, sig_line
                        )
                        if m_name == "<init>":
                            class_init_lines[cls_scope.dex_class].append((rel_path, sig_line))
                        scopes.append(_Scope("method"))
                    else:
                        scopes.append(_Scope("block"))
                    pending_renamed = None
                else:
                    scopes.append(_Scope("block"))
                    pending_renamed = None
            continue

        if tok == "}":
            flush_header()
            pending_renamed = None
            if scopes:
                scopes.pop()
            continue

        if tok == ";":
            header, start_line = flush_header()
            cls_scope = current_class_scope()
            if cls_scope is not None:
                assert cls_scope.dex_class is not None
                if "=" in header:
                    if _STATIC_WORD_RE.search(header):
                        static_field_lines.setdefault(cls_scope.dex_class, (rel_path, start_line))
                elif "(" in header:
                    method_sig = _parse_method_header(
                        header, cls_scope.java_name or "", pending_renamed
                    )
                    if method_sig is not None:
                        m_name, alias_name, p_types, ret_type, offset_lines = method_sig
                        sig_line = start_line + offset_lines
                        record_method(
                            cls_scope.dex_class, m_name, alias_name, p_types, ret_type, sig_line
                        )
            pending_renamed = None
            continue


def _strip_leading_annotations(header: str) -> tuple[str, int]:
    """Skip leading `@Annotation(...)` lines and return `(rest, skipped_newlines)`."""
    idx = 0
    n = len(header)
    skipped = 0
    while idx < n:
        while idx < n and header[idx].isspace():
            if header[idx] == "\n":
                skipped += 1
            idx += 1
        if idx < n and header[idx] == "@":
            idx += 1
            while idx < n and (header[idx].isalnum() or header[idx] in "._$"):
                idx += 1
            while idx < n and header[idx] in " \t":
                idx += 1
            if idx < n and header[idx] == "(":
                depth = 1
                idx += 1
                while idx < n and depth > 0:
                    if header[idx] == "(":
                        depth += 1
                    elif header[idx] == ")":
                        depth -= 1
                    elif header[idx] == "\n":
                        skipped += 1
                    idx += 1
            continue
        break
    return header[idx:], skipped


def _simplify_java_type(type_part: str) -> str:
    dims = ""
    while type_part.endswith("[]"):
        dims += "[]"
        type_part = type_part[:-2]
    simple = type_part.rsplit(".", 1)[-1].rsplit("$", 1)[-1]
    return simple + dims


def _parse_method_header(
    raw_header: str, class_java_name: str, pending_renamed: str | None
) -> tuple[str, str | None, tuple[str, ...], str, int] | None:
    stripped_ann, skipped_lines = _strip_leading_annotations(raw_header)
    header = stripped_ann.strip()
    if not header:
        return None
    if header == "static":
        return ("<clinit>", None, (), "void", skipped_lines)
    if "=" in header:
        return None

    # Find the parameter list `( ... )` before any `throws` clause.
    paren_open = header.find("(")
    if paren_open == -1:
        return None
    depth = 1
    pos = paren_open + 1
    while pos < len(header) and depth > 0:
        if header[pos] == "(":
            depth += 1
        elif header[pos] == ")":
            depth -= 1
        pos += 1
    if depth != 0:
        return None

    before_paren = header[:paren_open].strip()
    params_raw = header[paren_open + 1 : pos - 1].strip()
    after_paren = header[pos:].strip()
    if after_paren and not after_paren.startswith("throws "):
        return None

    # Method name is the last identifier before `(`.
    m_name_match = re.search(r"([A-Za-z_$][A-Za-z0-9_$]*)\s*$", before_paren)
    if not m_name_match:
        return None
    java_method_name = m_name_match.group(1)
    prefix_tokens = [
        tok for tok in _strip_generics(before_paren[: m_name_match.start()]).split()
        if tok not in _MODIFIERS
    ]
    if java_method_name == class_java_name and not prefix_tokens:
        dex_method_name = "<init>"
        alias_name = None
        ret_type = "void"
    elif not prefix_tokens:
        # Constructor of a class whose simple name wasn't matched, or not a method.
        return None
    else:
        dex_method_name = pending_renamed or java_method_name
        alias_name = java_method_name if pending_renamed else None
        ret_type = _simplify_java_type("".join(prefix_tokens))

    name_line_offset = skipped_lines + stripped_ann[: m_name_match.start()].count("\n")
    return dex_method_name, alias_name, _parse_java_params(params_raw), ret_type, name_line_offset


def _strip_generics(text: str) -> str:
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "<":
            depth += 1
        elif ch == ">":
            if depth > 0:
                depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _split_params(params_raw: str) -> list[str]:
    if not params_raw:
        return []
    parts: list[str] = []
    start = 0
    angle = 0
    paren = 0
    for idx, ch in enumerate(params_raw):
        if ch == "<":
            angle += 1
        elif ch == ">":
            if angle > 0:
                angle -= 1
        elif ch == "(":
            paren += 1
        elif ch == ")":
            if paren > 0:
                paren -= 1
        elif ch == "," and angle == 0 and paren == 0:
            parts.append(params_raw[start:idx].strip())
            start = idx + 1
    tail = params_raw[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_java_params(params_raw: str) -> tuple[str, ...]:
    types: list[str] = []
    for param in _split_params(params_raw):
        cleaned = _strip_generics(re.sub(r"@\w+(?:\([^)]*\))?", " ", param)).strip()
        tokens = [t for t in cleaned.split() if t != "final"]
        if len(tokens) < 2:
            types.append(tokens[0] if tokens else "")
            continue
        var_part = tokens[-1]
        type_part = "".join(tokens[:-1])
        if type_part.endswith("..."):
            type_part = type_part[:-3] + "[]"
        while var_part.endswith("[]"):
            type_part += "[]"
            var_part = var_part[:-2]
        dims = ""
        while type_part.endswith("[]"):
            dims += "[]"
            type_part = type_part[:-2]
        simple = type_part.rsplit(".", 1)[-1].rsplit("$", 1)[-1]
        types.append(simple + dims)
    return tuple(types)
