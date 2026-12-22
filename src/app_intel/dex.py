"""Extract class hierarchy and method call edges from Android DEX bytecode."""

import struct
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from app_intel.libraries import library_for

_NO_INDEX = 0xFFFFFFFF
_ENDIAN_CONSTANT = 0x12345678

# Dalvik instruction width in 16-bit code units, indexed by opcode (0x00..0xff).
# Unused opcodes are marked 0 and fail loudly if encountered.
_OPCODE_LENGTHS: tuple[int, ...] = (
    # 0x00..0x0f
    1, 1, 2, 3, 1, 2, 3, 1, 2, 3, 1, 1, 1, 1, 1, 1,
    # 0x10..0x1f
    1, 1, 1, 2, 3, 2, 2, 3, 5, 2, 2, 3, 2, 1, 1, 2,
    # 0x20..0x2f
    2, 1, 2, 2, 3, 3, 3, 1, 1, 2, 3, 3, 3, 2, 2, 2,
    # 0x30..0x3f
    2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 0, 0,
    # 0x40..0x4f
    0, 0, 0, 0, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2,
    # 0x50..0x5f
    2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2,
    # 0x60..0x6f
    2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 3,
    # 0x70..0x7f
    3, 3, 3, 0, 3, 3, 3, 3, 3, 0, 0, 1, 1, 1, 1, 1,
    # 0x80..0x8f
    1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
    # 0x90..0x9f
    2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2,
    # 0xa0..0xaf
    2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2,
    # 0xb0..0xbf
    1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
    # 0xc0..0xcf
    1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
    # 0xd0..0xdf
    2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2,
    # 0xe0..0xef
    2, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    # 0xf0..0xff
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4, 3, 3, 2, 2,
)

_INVOKE_KIND_BY_OPCODE: dict[int, str] = {
    0x6E: "virtual",
    0x6F: "super",
    0x70: "direct",
    0x71: "static",
    0x72: "interface",
    0x74: "virtual",
    0x75: "super",
    0x76: "direct",
    0x77: "static",
    0x78: "interface",
}


class DexParseError(Exception):
    """A DEX file in the APK was malformed or used an unsupported opcode."""


type MethodKey = tuple[str, str, str]  # (class_name, method_name, descriptor)


@dataclass(frozen=True)
class DexClass:
    class_name: str
    superclass: str | None
    interfaces: tuple[str, ...]
    is_app: bool


@dataclass(frozen=True)
class DexMethod:
    class_name: str
    method_name: str
    descriptor: str
    has_code: bool
    is_app: bool


@dataclass(frozen=True)
class CallEdge:
    caller: MethodKey
    callee: MethodKey
    invoke_kinds: tuple[str, ...]
    call_count: int


@dataclass(frozen=True)
class DexCallGraph:
    classes: list[DexClass]
    methods: list[DexMethod]
    edges: list[CallEdge]
    app_invoke_sites: int = 0
    skipped_invokes: dict[str, int] = field(default_factory=dict)


class CallGraphExtractor(Protocol):
    def extract(self, apk: Path) -> DexCallGraph:
        """Extract classes, methods, and call edges from `apk`."""


class DexCallGraphExtractor:
    """Pure-Python extractor reading all `classes*.dex` files in an APK."""

    def extract(self, apk: Path) -> DexCallGraph:
        apk = Path(apk)
        try:
            with zipfile.ZipFile(apk) as zf:
                dex_names = sorted(
                    name
                    for name in zf.namelist()
                    if "/" not in name and name.startswith("classes") and name.endswith(".dex")
                )
                if not dex_names:
                    raise DexParseError(f"No classes*.dex entries found in {apk}")
                dex_blobs = [zf.read(name) for name in dex_names]
        except zipfile.BadZipFile as exc:
            raise DexParseError(f"Invalid APK zip {apk}: {exc}") from exc

        return extract_dex_blobs(dex_blobs)


def extract_dex_blobs(blobs: list[bytes]) -> DexCallGraph:
    """Parse one or more raw DEX byte blobs into a combined `DexCallGraph`."""
    parsed_dexes = [_parse_dex(blob) for blob in blobs]

    classes_by_name: dict[str, DexClass] = {}
    app_methods: dict[MethodKey, DexMethod] = {}
    for dex in parsed_dexes:
        for cls in dex.classes:
            existing = classes_by_name.get(cls.class_name)
            if existing is None or (cls.superclass is not None and existing.superclass is None):
                classes_by_name[cls.class_name] = cls
        for method in dex.defined_app_methods:
            key = (method.class_name, method.method_name, method.descriptor)
            prev = app_methods.get(key)
            if prev is None or (method.has_code and not prev.has_code):
                app_methods[key] = method

    app_class_names = {name for name, cls in classes_by_name.items() if cls.is_app}
    methods_by_key: dict[MethodKey, DexMethod] = dict(app_methods)

    edge_counts: dict[tuple[MethodKey, MethodKey], int] = defaultdict(int)
    edge_kinds: dict[tuple[MethodKey, MethodKey], set[str]] = defaultdict(set)
    skipped_invokes: dict[str, int] = defaultdict(int)
    app_invoke_sites = 0

    for dex in parsed_dexes:
        for kind, count in dex.skipped_invokes.items():
            skipped_invokes[kind] += count
        for caller, callee, kind in dex.raw_invokes:
            app_invoke_sites += 1
            if callee not in methods_by_key:
                methods_by_key[callee] = DexMethod(
                    class_name=callee[0],
                    method_name=callee[1],
                    descriptor=callee[2],
                    has_code=False,
                    is_app=callee[0] in app_class_names,
                )
            pair = (caller, callee)
            edge_counts[pair] += 1
            edge_kinds[pair].add(kind)

    edges = [
        CallEdge(
            caller=caller,
            callee=callee,
            invoke_kinds=tuple(sorted(edge_kinds[(caller, callee)])),
            call_count=count,
        )
        for (caller, callee), count in edge_counts.items()
    ]
    classes = sorted(classes_by_name.values(), key=lambda c: c.class_name)
    methods = sorted(
        methods_by_key.values(),
        key=lambda m: (m.class_name, m.method_name, m.descriptor),
    )
    edges.sort(key=lambda e: (e.caller, e.callee))
    return DexCallGraph(
        classes=classes,
        methods=methods,
        edges=edges,
        app_invoke_sites=app_invoke_sites,
        skipped_invokes=dict(skipped_invokes),
    )


@dataclass
class _ParsedDex:
    classes: list[DexClass]
    defined_app_methods: list[DexMethod]
    raw_invokes: list[tuple[MethodKey, MethodKey, str]]
    skipped_invokes: dict[str, int]


def _descriptor_to_name(descriptor: str) -> str:
    """Convert `Lpkg/Cls;` to `pkg.Cls`; leave array descriptors like `[Lpkg/Cls;` intact."""
    if descriptor.startswith("L") and descriptor.endswith(";"):
        return descriptor[1:-1].replace("/", ".")
    return descriptor


def _read_uleb128(data: bytes, offset: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if offset >= len(data):
            raise DexParseError("Unexpected EOF while reading uleb128")
        byte = data[offset]
        offset += 1
        result |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            return result, offset
        shift += 7


def _decode_mutf8(raw: bytes) -> str:
    if b"\xc0\x80" in raw:
        raw = raw.replace(b"\xc0\x80", b"\x00")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("utf-8", errors="surrogatepass").encode(
                "utf-16", errors="surrogatepass"
            ).decode("utf-16", errors="replace")
        except UnicodeError:
            return raw.decode("utf-8", errors="replace")


def _parse_dex(data: bytes) -> _ParsedDex:
    if len(data) < 0x70:
        raise DexParseError("DEX file shorter than 112-byte header")
    if data[:4] != b"dex\n" or data[7:8] != b"\x00":
        raise DexParseError(f"Invalid DEX magic: {data[:8]!r}")
    endian_tag = struct.unpack_from("<I", data, 0x28)[0]
    if endian_tag != _ENDIAN_CONSTANT:
        raise DexParseError(f"Unsupported DEX endian tag: 0x{endian_tag:08x}")

    (
        string_ids_size,
        string_ids_off,
        type_ids_size,
        type_ids_off,
        proto_ids_size,
        proto_ids_off,
        _field_ids_size,
        _field_ids_off,
        method_ids_size,
        method_ids_off,
        class_defs_size,
        class_defs_off,
    ) = struct.unpack_from("<12I", data, 0x38)

    string_offs = struct.unpack_from(f"<{string_ids_size}I", data, string_ids_off)
    strings: list[str] = [""] * string_ids_size
    for idx, off in enumerate(string_offs):
        _, str_start = _read_uleb128(data, off)
        str_end = data.index(0, str_start)
        strings[idx] = _decode_mutf8(data[str_start:str_end])

    type_desc_idxs = struct.unpack_from(f"<{type_ids_size}I", data, type_ids_off)
    types = [strings[i] for i in type_desc_idxs]
    type_names = [_descriptor_to_name(t) for t in types]

    protos: list[str] = [""] * proto_ids_size
    for idx in range(proto_ids_size):
        _shorty_idx, ret_type_idx, params_off = struct.unpack_from("<3I", data, proto_ids_off + idx * 12)
        if params_off == 0:
            params_str = ""
        else:
            param_count = struct.unpack_from("<I", data, params_off)[0]
            param_idxs = struct.unpack_from(f"<{param_count}H", data, params_off + 4)
            params_str = "".join(types[p] for p in param_idxs)
        protos[idx] = f"({params_str}){types[ret_type_idx]}"

    methods: list[MethodKey] = [("", "", "")] * method_ids_size
    for idx in range(method_ids_size):
        class_idx, proto_idx, name_idx = struct.unpack_from("<HHI", data, method_ids_off + idx * 8)
        methods[idx] = (type_names[class_idx], strings[name_idx], protos[proto_idx])

    classes: list[DexClass] = []
    defined_app_methods: list[DexMethod] = []
    raw_invokes: list[tuple[MethodKey, MethodKey, str]] = []
    skipped_invokes: dict[str, int] = defaultdict(int)

    for idx in range(class_defs_size):
        (
            class_idx,
            _access_flags,
            superclass_idx,
            interfaces_off,
            _source_file_idx,
            _annotations_off,
            class_data_off,
            _static_values_off,
        ) = struct.unpack_from("<8I", data, class_defs_off + idx * 32)

        class_name = type_names[class_idx]
        superclass = None if superclass_idx == _NO_INDEX else type_names[superclass_idx]
        if interfaces_off == 0:
            interfaces: tuple[str, ...] = ()
        else:
            iface_count = struct.unpack_from("<I", data, interfaces_off)[0]
            iface_idxs = struct.unpack_from(f"<{iface_count}H", data, interfaces_off + 4)
            interfaces = tuple(type_names[i] for i in iface_idxs)

        is_app = library_for(class_name) is None
        classes.append(
            DexClass(
                class_name=class_name,
                superclass=superclass,
                interfaces=interfaces,
                is_app=is_app,
            )
        )

        if not is_app or class_data_off == 0:
            continue

        pos = class_data_off
        static_fields_size, pos = _read_uleb128(data, pos)
        instance_fields_size, pos = _read_uleb128(data, pos)
        direct_methods_size, pos = _read_uleb128(data, pos)
        virtual_methods_size, pos = _read_uleb128(data, pos)

        for _ in range(static_fields_size + instance_fields_size):
            _, pos = _read_uleb128(data, pos)
            _, pos = _read_uleb128(data, pos)

        for count in (direct_methods_size, virtual_methods_size):
            method_idx = 0
            for _ in range(count):
                diff, pos = _read_uleb128(data, pos)
                _m_flags, pos = _read_uleb128(data, pos)
                code_off, pos = _read_uleb128(data, pos)
                method_idx += diff
                caller = methods[method_idx]
                has_code = code_off != 0
                defined_app_methods.append(
                    DexMethod(
                        class_name=caller[0],
                        method_name=caller[1],
                        descriptor=caller[2],
                        has_code=has_code,
                        is_app=True,
                    )
                )
                if has_code:
                    _scan_code_item(
                        data, code_off, caller, methods, raw_invokes, skipped_invokes
                    )

    return _ParsedDex(
        classes=classes,
        defined_app_methods=defined_app_methods,
        raw_invokes=raw_invokes,
        skipped_invokes=dict(skipped_invokes),
    )


def _scan_code_item(
    data: bytes,
    code_off: int,
    caller: MethodKey,
    methods: list[MethodKey],
    raw_invokes: list[tuple[MethodKey, MethodKey, str]],
    skipped_invokes: dict[str, int],
) -> None:
    insns_size = struct.unpack_from("<I", data, code_off + 12)[0]
    insns_start = code_off + 16
    insns = struct.unpack_from(f"<{insns_size}H", data, insns_start)

    pos = 0
    while pos < insns_size:
        unit = insns[pos]
        opcode = unit & 0xFF
        if opcode == 0x00:
            if unit == 0x0100:  # packed-switch-payload
                size = insns[pos + 1]
                pos += 4 + size * 2
                continue
            if unit == 0x0200:  # sparse-switch-payload
                size = insns[pos + 1]
                pos += 2 + size * 4
                continue
            if unit == 0x0300:  # fill-array-data-payload
                elem_width = insns[pos + 1]
                size = insns[pos + 2] | (insns[pos + 3] << 16)
                pos += 4 + (size * elem_width + 1) // 2
                continue
            pos += 1
            continue

        width = _OPCODE_LENGTHS[opcode]
        if width == 0:
            raise DexParseError(
                f"Unknown Dalvik opcode 0x{opcode:02x} in {caller[0]}.{caller[1]}{caller[2]} at +{pos}"
            )

        kind = _INVOKE_KIND_BY_OPCODE.get(opcode)
        if kind is not None:
            callee_idx = insns[pos + 1]
            raw_invokes.append((caller, methods[callee_idx], kind))
        elif opcode in (0xFA, 0xFB):
            skipped_invokes["polymorphic"] += 1
        elif opcode in (0xFC, 0xFD):
            skipped_invokes["custom"] += 1

        pos += width

    if pos != insns_size:
        raise DexParseError(
            f"Instruction cursor mismatch in {caller[0]}.{caller[1]}{caller[2]}: "
            f"ended at {pos}, expected {insns_size}"
        )
