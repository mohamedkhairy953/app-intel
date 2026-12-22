"""Ask: tool-calling agent loop over code search, call graph, and extracted app facts."""

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import psycopg

from app_intel import db
from app_intel.budget import BudgetExceededError, check_budget, record_usage
from app_intel.callgraph import CallGraphError, find_callees, find_callers
from app_intel.citations import CitationReport, verify_citations
from app_intel.embeddings import Embedder, default_embedder
from app_intel.search import CodeSearcher, SearchError
from app_intel.semantic import count_summaries, semantic_search

MAX_READ_LINES = 200
MAX_TOOL_TURNS = 12

# Approximate USD per 1M tokens (input, output) for pilot cost reporting.
_MODEL_PRICING: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    # Approximate (third-party figures); deliberately on the high side for budget safety.
    "gemini-3.5-flash": (1.50, 9.00),
}

_MANIFEST_NAME_RE = re.compile(r'android:name="([^"]+)"')

SYSTEM_PROMPT = """You are an Android reverse-engineering analyst answering questions about a decompiled Android app.

Rules:
1. Always inspect the app using the provided tools before answering. Never guess class names, method names, or line numbers.
2. Every factual claim about implementation MUST cite the exact relative file path and 1-indexed line number in the form `path/to/File.java:123` (or `AndroidManifest.xml:15`).
3. Use `search_code` and `find_classes` to locate entry points, `read_file` to inspect exact lines before citing them, `find_callers` / `find_callees` to trace control flow, and `get_manifest` / `query_facts` for manifest, permissions, SDKs, URLs, and strings. When class names look obfuscated, try `semantic_search` first to find files by what they do, then `read_file` them.
4. Keep your answer concise, direct, and grounded strictly in what you read. If the evidence is incomplete or ambiguous, say so explicitly."""


class AskError(Exception):
    """Ask could not run (missing analysis, missing API key, or model error)."""


@dataclass(frozen=True)
class ToolCallRecord:
    name: str
    args: dict[str, Any]
    summary: str


@dataclass(frozen=True)
class ModelTurn:
    text: str | None
    tool_calls: list[tuple[str, dict[str, Any]]]
    input_tokens: int = 0
    output_tokens: int = 0
    raw_content: Any = None


@dataclass(frozen=True)
class AskResult:
    package: str
    version_name: str
    question: str
    answer: str
    model_used: str
    escalated: bool
    citations: CitationReport
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    elapsed_sec: float = 0.0


class AskModel(Protocol):
    """Minimal multi-turn tool-calling model interface so `ask_app` is testable offline."""

    def start_session(self, model_name: str, system_prompt: str, tool_schemas: list[dict[str, Any]]) -> Any:
        """Initialize a new conversation state for `model_name`."""

    def send(self, session: Any, user_message: str | None = None, tool_results: list[tuple[str, dict[str, Any]]] | None = None) -> ModelTurn:
        """Advance the session with either a user prompt or tool responses."""


def estimate_cost(model_name: str, input_tokens: int, output_tokens: int) -> float:
    for prefix, (in_rate, out_rate) in _MODEL_PRICING.items():
        if model_name.startswith(prefix):
            return (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0
    return 0.0


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "search_code",
        "description": "Regex or literal search over the app's decompiled source files using ripgrep. Returns file:line matches.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "pattern": {"type": "STRING", "description": "Regex or literal search pattern"},
                "glob": {"type": "STRING", "description": "Optional ripgrep file glob filter (e.g. '*.java')"},
                "ignore_case": {"type": "BOOLEAN", "description": "Case-insensitive search"},
                "fixed_strings": {"type": "BOOLEAN", "description": "Treat pattern as literal text"},
                "limit": {"type": "INTEGER", "description": "Max matches to return (default 30, max 100)"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "read_file",
        "description": "Read numbered source lines from a relative path inside the app's decompiled directory (e.g. 'AndroidManifest.xml' or 'org/example/Foo.java').",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "file": {"type": "STRING", "description": "Relative file path inside the app's source directory"},
                "start_line": {"type": "INTEGER", "description": "1-indexed start line (default 1)"},
                "end_line": {"type": "INTEGER", "description": "1-indexed end line inclusive (default start_line + 119, max 200 lines)"},
            },
            "required": ["file"],
        },
    },
    {
        "name": "semantic_search",
        "description": "Find source files by what they DO, using LLM summaries of the code. Best for obfuscated apps where class names are meaningless. Returns file, class name, a suggested readable name and a summary. Always `read_file` a hit before citing it.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "What the code does, in plain English"},
                "limit": {"type": "INTEGER", "description": "Max results to return (default 8)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "find_classes",
        "description": "Search the app's class catalog by substring (case-insensitive) and return class names with their relative file paths.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Substring to match against class name or file path"},
                "limit": {"type": "INTEGER", "description": "Max classes to return (default 30)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "find_callers",
        "description": "Find static callers of a method in the DEX call graph (including inferred override and creation hops).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target": {"type": "STRING", "description": "Method query: full 'pkg.Cls.method(Desc)', short 'Cls.method', or bare 'method'"},
                "depth": {"type": "INTEGER", "description": "Traversal depth (default 1, max 3)"},
                "limit": {"type": "INTEGER", "description": "Max caller hops to return (default 25)"},
            },
            "required": ["target"],
        },
    },
    {
        "name": "find_callees",
        "description": "Find static callees invoked by a method in the DEX call graph.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target": {"type": "STRING", "description": "Method query: full 'pkg.Cls.method(Desc)', short 'Cls.method', or bare 'method'"},
                "depth": {"type": "INTEGER", "description": "Traversal depth (default 1, max 3)"},
                "limit": {"type": "INTEGER", "description": "Max callee hops to return (default 25)"},
            },
            "required": ["target"],
        },
    },
    {
        "name": "get_manifest",
        "description": "Return the app's manifest summary: version, SDK levels, permissions, and declared components (activities, services, receivers, providers). Each permission and component carries its `line` in AndroidManifest.xml; cite that exact line, never guess one.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "exported_only": {"type": "BOOLEAN", "description": "If true, list only exported components"},
            },
        },
    },
    {
        "name": "query_facts",
        "description": "Query extracted static facts for this app: 'urls', 'strings', 'sdks', 'permissions', or 'components'.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "kind": {
                    "type": "STRING",
                    "description": "One of: urls, strings, sdks, permissions, components",
                },
                "query": {"type": "STRING", "description": "Optional case-insensitive substring filter"},
                "limit": {"type": "INTEGER", "description": "Max rows to return (default 30)"},
            },
            "required": ["kind"],
        },
    },
]


class AppToolbox:
    """Executes agent tool calls scoped to a single analyzed app version."""

    def __init__(
        self,
        conn: psycopg.Connection,
        version: db.AnalyzedVersion,
        app_dir: Path,
        searcher: CodeSearcher,
        embedder: Embedder | None = None,
    ):
        self.conn = conn
        self.version = version
        self.app_dir = Path(app_dir).resolve()
        self.searcher = searcher
        self.embedder = embedder
        self._manifest_line_cache: dict[str, int] | None = None

    def dispatch(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        handlers = {
            "search_code": self._search_code,
            "read_file": self._read_file,
            "semantic_search": self._semantic_search,
            "find_classes": self._find_classes,
            "find_callers": self._find_callers,
            "find_callees": self._find_callees,
            "get_manifest": self._get_manifest,
            "query_facts": self._query_facts,
        }
        handler = handlers.get(name)
        if handler is None:
            return {"error": f"Unknown tool: {name}"}, "unknown tool"
        try:
            result = handler(args or {})
        except Exception as exc:
            return {"error": str(exc)}, f"error: {exc}"
        return result, self._summarize(name, result)

    def _summarize(self, name: str, result: dict[str, Any]) -> str:
        if "error" in result:
            return f"error: {result['error']}"
        if name == "search_code":
            return f"{len(result.get('matches', []))} matches"
        if name == "read_file":
            return f"{result.get('file')}:{result.get('start_line')}-{result.get('end_line')}"
        if name == "find_classes":
            return f"{len(result.get('classes', []))} classes"
        if name in ("find_callers", "find_callees"):
            return f"{len(result.get('hops', []))} hops"
        if name == "get_manifest":
            return f"{len(result.get('permissions', []))} perms, {len(result.get('components', []))} components"
        if name == "query_facts":
            return f"{len(result.get('rows', []))} rows"
        if name == "semantic_search":
            return f"{len(result.get('results', []))} results"
        return "ok"

    def _semantic_search(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        if not query:
            return {"error": "query is required"}
        if count_summaries(self.conn, self.version.version_id) == 0:
            return {
                "results": [],
                "note": f"No summaries for this app yet. Run: app-intel summarize {self.version.package}. "
                "Use search_code or find_classes instead.",
            }
        embedder = self.embedder or default_embedder()
        limit = max(1, min(int(args.get("limit", 8)), 25))
        hits = semantic_search(self.conn, embedder, self.version.version_id, query, limit)
        return {
            "results": [
                {
                    "file": h.file,
                    "class_name": h.class_name,
                    "suggested_name": h.suggested_name,
                    "summary": h.summary,
                    "similarity": round(h.similarity, 3),
                }
                for h in hits
            ]
        }

    def _search_code(self, args: dict[str, Any]) -> dict[str, Any]:
        pattern = str(args.get("pattern", "")).strip()
        if not pattern:
            return {"error": "pattern is required"}
        limit = max(1, min(int(args.get("limit", 30)), 100))
        try:
            matches, truncated = self.searcher.search(
                self.app_dir,
                pattern,
                ignore_case=bool(args.get("ignore_case", False)),
                fixed_strings=bool(args.get("fixed_strings", False)),
                glob=args.get("glob") or None,
                limit=limit,
            )
        except SearchError as exc:
            return {"error": str(exc)}
        return {
            "matches": [{"file": m.file, "line": m.line, "text": m.text} for m in matches],
            "truncated": truncated,
        }

    def _read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        rel = str(args.get("file", "")).strip().lstrip("./")
        if not rel:
            return {"error": "file is required"}
        target = (self.app_dir / rel).resolve()
        try:
            target.relative_to(self.app_dir)
        except ValueError:
            return {"error": f"Path escapes source directory: {rel}"}
        if not target.is_file():
            return {"error": f"File not found: {rel}"}

        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(lines)
        start = max(1, int(args.get("start_line", 1)))
        requested_end = args.get("end_line")
        end = int(requested_end) if requested_end is not None else start + 119
        end = min(total, max(start, min(end, start + MAX_READ_LINES - 1)))
        numbered = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
        return {
            "file": rel,
            "start_line": start,
            "end_line": end,
            "total_lines": total,
            "content": "\n".join(numbered),
        }

    def _find_classes(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        limit = max(1, min(int(args.get("limit", 30)), 100))
        like = f"%{query}%"
        rows = self.conn.execute(
            """
            SELECT name, file
            FROM classes
            WHERE version_id = %s AND (name ILIKE %s OR file ILIKE %s)
            ORDER BY name
            LIMIT %s
            """,
            (self.version.version_id, like, like, limit),
        ).fetchall()
        return {"classes": [{"name": name, "file": file} for name, file in rows]}

    def _format_hops(self, result: Any) -> dict[str, Any]:
        hops = []
        for h in result.hops:
            m = h.method
            hops.append(
                {
                    "depth": h.depth,
                    "class": m.class_name,
                    "method": m.method_name,
                    "descriptor": m.descriptor,
                    "file": m.file,
                    "line": m.line,
                    "is_app": m.is_app,
                    "invoke_kinds": list(h.invoke_kinds),
                    "call_count": h.call_count,
                    "via": h.via,
                    "via_detail": h.via_detail,
                }
            )
        out: dict[str, Any] = {"hops": hops, "truncated": result.truncated}
        if result.note:
            out["note"] = result.note
        return out

    def _find_callers(self, args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", "")).strip()
        if not target:
            return {"error": "target is required"}
        depth = max(1, min(int(args.get("depth", 1)), 3))
        limit = max(1, min(int(args.get("limit", 25)), 100))
        try:
            res = find_callers(
                self.conn,
                self.version.package,
                target,
                version_name=self.version.version_name,
                depth=depth,
                limit=limit,
            )
        except CallGraphError as exc:
            return {"error": str(exc)}
        return self._format_hops(res)

    def _find_callees(self, args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", "")).strip()
        if not target:
            return {"error": "target is required"}
        depth = max(1, min(int(args.get("depth", 1)), 3))
        limit = max(1, min(int(args.get("limit", 25)), 100))
        try:
            res = find_callees(
                self.conn,
                self.version.package,
                target,
                version_name=self.version.version_name,
                depth=depth,
                limit=limit,
            )
        except CallGraphError as exc:
            return {"error": str(exc)}
        return self._format_hops(res)

    def _manifest_lines(self) -> dict[str, int]:
        """Map each `android:name` value in AndroidManifest.xml to its first 1-indexed line."""
        if self._manifest_line_cache is None:
            lines: dict[str, int] = {}
            try:
                text = (self.app_dir / "AndroidManifest.xml").read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            for number, line in enumerate(text.splitlines(), start=1):
                for match in _MANIFEST_NAME_RE.finditer(line):
                    lines.setdefault(match.group(1), number)
            self._manifest_line_cache = lines
        return self._manifest_line_cache

    def _get_manifest(self, args: dict[str, Any]) -> dict[str, Any]:
        vid = self.version.version_id
        manifest_lines = self._manifest_lines()
        an = self.conn.execute(
            """
            SELECT apk_package, version_code, version_name, min_sdk, target_sdk,
                   app_classes, library_classes
            FROM analyses
            WHERE version_id = %s
            """,
            (vid,),
        ).fetchone()
        perms = [
            {"name": r[0], "line": manifest_lines.get(r[0])}
            for r in self.conn.execute(
                "SELECT name FROM permissions WHERE version_id = %s ORDER BY name", (vid,)
            ).fetchall()
        ]
        comp_sql = "SELECT kind, name, exported FROM components WHERE version_id = %s"
        if args.get("exported_only"):
            comp_sql += " AND exported IS TRUE"
        comp_sql += " ORDER BY kind, name LIMIT 120"
        comps = [
            {"kind": k, "name": n, "exported": e, "line": manifest_lines.get(n)}
            for k, n, e in self.conn.execute(comp_sql, (vid,)).fetchall()
        ]
        return {
            "package": an[0] if an else self.version.package,
            "version_code": an[1] if an else self.version.version_code,
            "version_name": an[2] if an else self.version.version_name,
            "min_sdk": an[3] if an else None,
            "target_sdk": an[4] if an else None,
            "app_classes": an[5] if an else None,
            "library_classes": an[6] if an else None,
            "permissions": perms,
            "components": comps,
        }

    def _query_facts(self, args: dict[str, Any]) -> dict[str, Any]:
        kind = str(args.get("kind", "")).strip().lower()
        query = str(args.get("query", "")).strip()
        limit = max(1, min(int(args.get("limit", 30)), 100))
        vid = self.version.version_id
        like = f"%{query}%"

        if kind == "urls":
            rows = self.conn.execute(
                """
                SELECT url, host, file, line FROM urls
                WHERE version_id = %s AND (url ILIKE %s OR host ILIKE %s OR file ILIKE %s)
                ORDER BY host, url LIMIT %s
                """,
                (vid, like, like, like, limit),
            ).fetchall()
            return {"rows": [{"url": u, "host": h, "file": f, "line": ln} for u, h, f, ln in rows]}

        if kind == "strings":
            rows = self.conn.execute(
                """
                SELECT name, value FROM strings
                WHERE version_id = %s AND (name ILIKE %s OR value ILIKE %s)
                ORDER BY name LIMIT %s
                """,
                (vid, like, like, limit),
            ).fetchall()
            return {"rows": [{"name": n, "value": v[:200]} for n, v in rows]}

        if kind == "sdks":
            rows = self.conn.execute(
                """
                SELECT name, classes FROM sdks
                WHERE version_id = %s AND name ILIKE %s
                ORDER BY classes DESC LIMIT %s
                """,
                (vid, like, limit),
            ).fetchall()
            return {"rows": [{"name": n, "classes": c} for n, c in rows]}

        if kind == "permissions":
            rows = self.conn.execute(
                """
                SELECT name FROM permissions
                WHERE version_id = %s AND name ILIKE %s
                ORDER BY name LIMIT %s
                """,
                (vid, like, limit),
            ).fetchall()
            manifest_lines = self._manifest_lines()
            return {"rows": [{"name": n, "file": "AndroidManifest.xml", "line": manifest_lines.get(n)} for (n,) in rows]}

        if kind == "components":
            rows = self.conn.execute(
                """
                SELECT kind, name, exported FROM components
                WHERE version_id = %s AND (name ILIKE %s OR kind ILIKE %s)
                ORDER BY kind, name LIMIT %s
                """,
                (vid, like, like, limit),
            ).fetchall()
            manifest_lines = self._manifest_lines()
            return {
                "rows": [
                    {"kind": k, "name": n, "exported": e, "file": "AndroidManifest.xml", "line": manifest_lines.get(n)}
                    for k, n, e in rows
                ]
            }

        return {"error": f"Unsupported fact kind '{kind}'. Use: urls, strings, sdks, permissions, components"}


class GeminiAskModel:
    """Google GenAI SDK adapter for the multi-turn tool-calling agent loop."""

    def __init__(self, api_key: str):
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise AskError("google-genai is not installed. Run: uv sync") from exc
        self._genai = genai
        self._types = types
        self._client = genai.Client(api_key=api_key)

    def start_session(
        self, model_name: str, system_prompt: str, tool_schemas: list[dict[str, Any]]
    ) -> dict[str, Any]:
        types = self._types
        declarations = [
            types.FunctionDeclaration(
                name=schema["name"],
                description=schema["description"],
                parameters=schema.get("parameters"),
            )
            for schema in tool_schemas
        ]
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=[types.Tool(function_declarations=declarations)] if declarations else None,
            temperature=0.1,
        )
        return {"model": model_name, "config": config, "contents": []}

    def send(
        self,
        session: dict[str, Any],
        user_message: str | None = None,
        tool_results: list[tuple[str, dict[str, Any]]] | None = None,
    ) -> ModelTurn:
        types = self._types
        if user_message is not None:
            session["contents"].append(
                types.Content(role="user", parts=[types.Part.from_text(text=user_message)])
            )
        if tool_results is not None:
            parts = [
                types.Part.from_function_response(name=name, response=payload)
                for name, payload in tool_results
            ]
            session["contents"].append(types.Content(role="user", parts=parts))

        try:
            response = self._client.models.generate_content(
                model=session["model"],
                contents=session["contents"],
                config=session["config"],
            )
        except Exception as exc:
            raise AskError(f"Gemini API call failed ({session['model']}): {exc}") from exc

        candidate = response.candidates[0] if response.candidates else None
        content = candidate.content if candidate else None
        if content is not None:
            session["contents"].append(content)

        tool_calls: list[tuple[str, dict[str, Any]]] = []
        text_parts: list[str] = []
        if content and content.parts:
            for part in content.parts:
                if getattr(part, "function_call", None):
                    fc = part.function_call
                    tool_calls.append((fc.name, dict(fc.args or {})))
                elif getattr(part, "text", None):
                    text_parts.append(part.text)

        usage = getattr(response, "usage_metadata", None)
        in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
        out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
        return ModelTurn(
            text="\n".join(text_parts).strip() if text_parts else None,
            tool_calls=tool_calls,
            input_tokens=in_tok,
            output_tokens=out_tok,
            raw_content=content,
        )


def _run_loop(
    conn: psycopg.Connection,
    model: AskModel,
    model_name: str,
    toolbox: AppToolbox,
    prompt: str,
    max_turns: int,
    *,
    budget_usd: float | None = None,
    usage_kind: str = "ask",
) -> tuple[str, list[ToolCallRecord], int, int]:
    session = model.start_session(model_name, SYSTEM_PROMPT, TOOL_SCHEMAS)
    records: list[ToolCallRecord] = []
    in_tokens = 0
    out_tokens = 0

    def _call_model(
        *, user_message: str | None = None, tool_results: list[tuple[str, dict[str, Any]]] | None = None
    ) -> ModelTurn:
        nonlocal in_tokens, out_tokens
        check_budget(conn, budget_usd)
        turn = model.send(session, user_message=user_message, tool_results=tool_results)
        in_tokens += turn.input_tokens
        out_tokens += turn.output_tokens
        turn_cost = estimate_cost(model_name, turn.input_tokens, turn.output_tokens)
        record_usage(
            conn,
            kind=usage_kind,
            package=toolbox.version.package,
            model=model_name,
            input_tokens=turn.input_tokens,
            output_tokens=turn.output_tokens,
            estimated_cost_usd=turn_cost,
        )
        return turn

    turn = _call_model(user_message=prompt)

    for _ in range(max_turns):
        if not turn.tool_calls:
            return turn.text or "", records, in_tokens, out_tokens

        responses: list[tuple[str, dict[str, Any]]] = []
        for name, args in turn.tool_calls:
            payload, summary = toolbox.dispatch(name, args)
            records.append(ToolCallRecord(name=name, args=args, summary=summary))
            responses.append((name, payload))

        turn = _call_model(tool_results=responses)

    # Force a final grounded answer if the tool budget was exhausted.
    disable_tools = getattr(model, "disable_tools", None)
    if disable_tools is not None:
        disable_tools(session)
    final_turn = _call_model(
        user_message="Tool budget reached. Provide your best answer now using only the verified file:line references you already read.",
    )
    return final_turn.text or "", records, in_tokens, out_tokens


def ask_app(
    conn: psycopg.Connection,
    sources_root: Path,
    searcher: CodeSearcher,
    model: AskModel,
    package: str,
    question: str,
    *,
    version_name: str | None = None,
    model_name: str = "gemini-3.5-flash-lite",
    escalate_model: str | None = "gemini-3.5-flash",
    max_turns: int = MAX_TOOL_TURNS,
    budget_usd: float | None = None,
    embedder: Embedder | None = None,
) -> AskResult:
    """Answer `question` about `package` with verified `file:line` citations."""
    t0 = time.perf_counter()
    check_budget(conn, budget_usd)
    try:
        version = db.resolve_version(conn, package, version_name=version_name)
    except db.VersionNotFoundError as exc:
        raise AskError(str(exc)) from exc

    app_dir = Path(sources_root) / version.source_dir
    if not app_dir.is_dir():
        raise AskError(f"Source directory missing for {version.package}: {app_dir}")

    toolbox = AppToolbox(conn, version, app_dir, searcher, embedder=embedder)
    prompt = f"App: {version.package} (version {version.version_name})\nQuestion: {question}"

    answer, records, in_tok, out_tok = _run_loop(
        conn, model, model_name, toolbox, prompt, max_turns, budget_usd=budget_usd, usage_kind="ask"
    )
    citations = verify_citations(app_dir, answer)
    used_model = model_name
    escalated = False
    total_cost = estimate_cost(model_name, in_tok, out_tok)

    needs_escalation = (
        escalate_model is not None
        and escalate_model != model_name
        and (bool(citations.invalid) or citations.total == 0)
    )
    if needs_escalation:
        check_budget(conn, budget_usd)
        escalated = True
        used_model = escalate_model
        bad = ", ".join(f"{c.label} ({c.reason})" for c in citations.invalid) or "no file:line citations"
        retry_prompt = (
            f"{prompt}\n\n"
            f"Note: an initial pass failed citation verification ({bad}). "
            f"Verify every cited file and line number with `read_file` before answering."
        )
        answer, esc_records, esc_in, esc_out = _run_loop(
            conn,
            model,
            escalate_model,
            toolbox,
            retry_prompt,
            max_turns,
            budget_usd=budget_usd,
            usage_kind="ask_escalate",
        )
        records.extend(esc_records)
        in_tok += esc_in
        out_tok += esc_out
        total_cost += estimate_cost(escalate_model, esc_in, esc_out)
        citations = verify_citations(app_dir, answer)

    return AskResult(
        package=version.package,
        version_name=version.version_name,
        question=question,
        answer=answer,
        model_used=used_model,
        escalated=escalated,
        citations=citations,
        tool_calls=records,
        input_tokens=in_tok,
        output_tokens=out_tok,
        estimated_cost_usd=total_cost,
        elapsed_sec=time.perf_counter() - t0,
    )
