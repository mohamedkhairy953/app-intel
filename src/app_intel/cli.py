"""Command line for the pilot: `app-intel discover | acquire | analyze | index | search | callers | callees | ask | eval | status`."""

import argparse
import shutil
from pathlib import Path

import psycopg

from app_intel import db
from app_intel.acquire import acquire
from app_intel.analyze import analyze
from app_intel.apkeep import ApkeepDownloader
from app_intel.apkstore import ApkStore
from app_intel.applist import read_app_list
from app_intel.ask import AskError, ask_app
from app_intel.ask_runtime import MissingApiKeyError, build_ask_dependencies
from app_intel.budget import BudgetExceededError, total_spend_usd
from app_intel.callgraph import CallGraphError, CallHop, find_callees, find_callers
from app_intel.dex import DexCallGraphExtractor
from app_intel.discover import discover
from app_intel.embeddings import default_embedder
from app_intel.eval import load_questions, run_eval
from app_intel.index import DeepIndexError, build_deep_index
from app_intel.jadx import JadxDecompiler
from app_intel.playstore import fetch_listing
from app_intel.search import RipgrepSearcher, SearchError, search_code
from app_intel.settings import Settings, load_settings
from app_intel import summarize as summarize_mod


def _discover(conn: psycopg.Connection, settings: Settings, _args: argparse.Namespace) -> int:
    try:
        packages = read_app_list(settings.app_list)
    except FileNotFoundError:
        print(f"App list not found: {settings.app_list}")
        print("Create it with one package name per line, for example: com.example.app")
        return 2

    result = discover(conn, packages, fetch_listing)
    for package, version in result.new_versions:
        print(f"new version: {package} {version}")
    if not result.new_versions:
        print("No new versions.")
    for package, error in result.errors.items():
        print(f"could not look up {package}: {error}")
    return 1 if result.errors else 0


def _acquire(conn: psycopg.Connection, settings: Settings, _args: argparse.Namespace) -> int:
    downloader = ApkeepDownloader(
        settings.apkeep, source=settings.source, ini=settings.apkeep_ini
    )
    result = acquire(
        conn,
        downloader,
        ApkStore(settings.apks_dir),
        settings.incoming_dir,
        delay=settings.delay,
    )
    for package, version in result.acquired:
        print(f"acquired: {package} {version}")
    for package, error in result.failed.items():
        print(f"failed: {package}: {error}")
    if not result.acquired and not result.failed:
        print("Nothing to download.")
    return 1 if result.failed else 0


def _analyze(conn: psycopg.Connection, settings: Settings, _args: argparse.Namespace) -> int:
    # On Windows the launcher is jadx.bat, which is only found by a PATH lookup.
    decompiler = JadxDecompiler(
        shutil.which(settings.jadx) or settings.jadx, threads=settings.jadx_threads
    )
    result = analyze(
        conn, decompiler, ApkStore(settings.apks_dir), settings.sources_dir, settings.work_dir
    )
    for package, version in result.analyzed:
        print(f"analyzed: {package} {version}")
    for package, error in result.failed.items():
        print(f"failed: {package}: {error}")
    if not result.analyzed and not result.failed:
        print("Nothing to analyze.")
    return 1 if result.failed else 0


def _index(conn: psycopg.Connection, settings: Settings, args: argparse.Namespace) -> int:
    extractor = DexCallGraphExtractor()
    try:
        result = build_deep_index(
            conn,
            ApkStore(settings.apks_dir),
            settings.sources_dir,
            extractor,
            package=args.package,
            force=args.force,
        )
    except DeepIndexError as exc:
        print(exc)
        return 1

    for package, version in result.indexed:
        print(f"indexed: {package} {version}")
    for package, error in result.failed.items():
        print(f"failed: {package}: {error}")
    if not result.indexed and not result.failed:
        print("Nothing to index.")
    return 1 if result.failed else 0


def _search(conn: psycopg.Connection, settings: Settings, args: argparse.Namespace) -> int:
    searcher = RipgrepSearcher(shutil.which(settings.rg) or settings.rg)
    try:
        result = search_code(
            conn,
            settings.sources_dir,
            searcher,
            args.package,
            args.pattern,
            version_name=args.version,
            ignore_case=args.ignore_case,
            fixed_strings=args.fixed_strings,
            glob=args.glob,
            limit=args.limit,
        )
    except SearchError as exc:
        print(exc)
        return 1

    for match in result.matches:
        print(f"{match.file}:{match.line}: {match.text}")
    if not result.matches:
        print("No matches.")
    elif result.truncated:
        print(f"... truncated at {args.limit} matches")
    return 0


def _format_hop(hop: CallHop) -> str:
    m = hop.method
    indent = "  " * (hop.depth - 1)
    loc = (
        f"{m.file}:{m.line}"
        if m.file and m.line
        else (m.file or ("<no source>" if m.is_app else "<external>"))
    )
    if hop.via == "override":
        tag = f" [via override of {hop.via_detail}]"
    elif hop.via == "creation":
        tag = f" [via creation of {hop.via_detail}]"
    else:
        tag = ""
    kinds = ",".join(hop.invoke_kinds)
    return f"{indent}{m.class_name}.{m.method_name}{m.descriptor}  ({loc})  [{kinds} x{hop.call_count}]{tag}"


def _callers(conn: psycopg.Connection, _settings: Settings, args: argparse.Namespace) -> int:
    try:
        result = find_callers(
            conn,
            args.package,
            args.target,
            version_name=args.version,
            depth=args.depth,
            limit=args.limit,
        )
    except CallGraphError as exc:
        print(exc)
        return 1

    for hop in result.hops:
        print(_format_hop(hop))
    if result.note:
        print(result.note)
    elif result.truncated:
        print(f"... truncated at {args.limit} callers")
    return 0


def _callees(conn: psycopg.Connection, _settings: Settings, args: argparse.Namespace) -> int:
    try:
        result = find_callees(
            conn,
            args.package,
            args.target,
            version_name=args.version,
            depth=args.depth,
            limit=args.limit,
        )
    except CallGraphError as exc:
        print(exc)
        return 1

    for hop in result.hops:
        print(_format_hop(hop))
    if not result.hops:
        print("No callees.")
    elif result.truncated:
        print(f"... truncated at {args.limit} callees")
    return 0


def _ask(conn: psycopg.Connection, settings: Settings, args: argparse.Namespace) -> int:
    try:
        searcher, model = build_ask_dependencies(settings)
    except MissingApiKeyError as exc:
        print(exc)
        return 2

    escalate = None if args.no_escalate else (args.escalate_model or settings.escalate_model)
    budget = settings.budget_usd if args.budget is None else args.budget
    try:
        result = ask_app(
            conn,
            settings.sources_dir,
            searcher,
            model,
            args.package,
            args.question,
            version_name=args.version,
            model_name=args.model or settings.ask_model,
            escalate_model=escalate,
            budget_usd=budget,
        )
    except (AskError, BudgetExceededError) as exc:
        print(exc)
        return 1

    print(result.answer)
    print()
    esc_tag = " (escalated)" if result.escalated else ""
    print(
        f"[{result.model_used}{esc_tag} | {len(result.tool_calls)} tool calls | "
        f"{result.citations.total} citations ({len(result.citations.verified)} verified, "
        f"{len(result.citations.invalid)} invalid) | "
        f"{result.input_tokens} in / {result.output_tokens} out | "
        f"${result.estimated_cost_usd:.4f} | {result.elapsed_sec:.1f}s]"
    )
    for bad in result.citations.invalid:
        print(f"  invalid citation: {bad.label} ({bad.reason})")
    return 0 if not result.citations.invalid else 1


def _summarize(conn: psycopg.Connection, settings: Settings, args: argparse.Namespace) -> int:
    model_name = args.model or settings.ask_model
    try:
        version = db.resolve_version(conn, args.package, version_name=args.version)
    except db.VersionNotFoundError as exc:
        print(exc)
        return 1

    est = summarize_mod.estimate(
        conn, settings.sources_dir, version, model_name=model_name, prefix=args.prefix
    )
    s = est.stats
    print(
        f"{version.package} {version.version_name}: {est.files} files to summarize "
        f"(skipped: {s.generated} generated, {s.too_small} too small, {s.already_done} already done, "
        f"{s.missing} missing)"
    )
    print(
        f"estimate with {model_name}: ~{est.input_tokens:,} in / ~{est.output_tokens:,} out tokens, "
        f"~${est.cost_usd:.2f}"
    )
    if args.estimate:
        return 0

    try:
        _, model = build_ask_dependencies(settings)
    except MissingApiKeyError as exc:
        print(exc)
        return 2
    budget = settings.budget_usd if args.budget is None else args.budget
    try:
        embedder = default_embedder()
    except RuntimeError as exc:
        print(exc)
        return 1

    report = summarize_mod.summarize_version(
        conn,
        settings.sources_dir,
        model,
        version,
        model_name=model_name,
        budget_usd=budget,
        limit=args.limit,
        workers=max(1, args.workers),
        embedder=embedder,
        prefix=args.prefix,
    )
    print(
        f"summarized {report.summarized} | failed {report.failed} | embedded {report.embedded} | "
        f"{report.input_tokens:,} in / {report.output_tokens:,} out | ${report.cost_usd:.4f}"
    )
    if report.error:
        print(report.error)
    return 1 if report.stopped_by_budget or report.error else 0


def _eval(conn: psycopg.Connection, settings: Settings, args: argparse.Namespace) -> int:
    try:
        searcher, model = build_ask_dependencies(settings)
    except MissingApiKeyError as exc:
        print(exc)
        return 2

    questions_path = Path(args.file)
    if not questions_path.is_file():
        print(f"Eval file not found: {questions_path}")
        return 2

    questions = load_questions(questions_path)
    if args.package:
        questions = [q for q in questions if q.package == args.package]
    if args.limit:
        questions = questions[: args.limit]

    escalate = None if args.no_escalate else (args.escalate_model or settings.escalate_model)
    budget = settings.budget_usd if args.budget is None else args.budget
    report = run_eval(
        conn,
        settings.sources_dir,
        searcher,
        model,
        questions,
        model_name=args.model or settings.ask_model,
        escalate_model=escalate,
        budget_usd=budget,
    )

    for case in report.cases:
        status = "PASS" if case.passed else "FAIL"
        if case.error:
            print(f"[{status}] {case.question.id} ({case.question.package}): ERROR {case.error}")
            continue
        assert case.ask_result is not None
        r = case.ask_result
        print(
            f"[{status}] {case.question.id} ({case.question.package}): "
            f"cites={len(r.citations.verified)}/{r.citations.total} "
            f"file={case.matched_expected_file} kw={case.matched_keywords} "
            f"model={r.model_used} cost=${r.estimated_cost_usd:.4f}"
        )
    print(
        f"\nScore: {report.passed}/{report.total} passed | "
        f"citations valid: {report.citation_pass}/{report.total} | "
        f"tokens: {report.total_input_tokens} in / {report.total_output_tokens} out | "
        f"est. cost: ${report.total_cost_usd:.4f}"
    )
    return 0 if report.passed == report.total else 1


def _size(size: int | None) -> str:
    if size is None:
        return ""
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB"):
        value /= 1024
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
    raise AssertionError("unreachable")


def _status(conn: psycopg.Connection, _settings: Settings, _args: argparse.Namespace) -> int:
    rows = conn.execute(
        """
        SELECT v.package, v.version_name, v.status, v.apk_size,
               a.status, a.app_classes,
               d.status, d.methods_count, d.edges_count,
               d.code_methods_count, d.mapped_lines_count
        FROM app_versions v
        LEFT JOIN analyses a ON a.version_id = v.id
        LEFT JOIN deep_indexes d ON d.version_id = v.id
        ORDER BY v.package, v.id
        """
    ).fetchall()
    if not rows:
        print("No apps yet. Run: app-intel discover")
        return 0
    for (
        package,
        version,
        status,
        size,
        analysis,
        app_classes,
        deep_status,
        methods_count,
        edges_count,
        code_methods_count,
        mapped_lines_count,
    ) in rows:
        detail = ""
        if deep_status == "done":
            status = "indexed"
            cov = (
                f", {100 * mapped_lines_count / code_methods_count:.1f}% lines"
                if code_methods_count
                else ""
            )
            detail = f"{app_classes} app classes ({methods_count} methods, {edges_count} edges{cov})"
        elif deep_status == "failed":
            status = "index-failed"
        elif analysis == "done":
            status, detail = "analyzed", f"{app_classes} app classes"
        elif analysis == "failed":
            status = "analysis-failed"
        print(f"{package:<40} {version:<18} {status:<15} {_size(size):<10} {detail}".rstrip())
    spent = total_spend_usd(conn)
    if spent > 0:
        cap = f" / ${_settings.budget_usd:.2f} cap" if _settings.budget_usd is not None else ""
        print(f"\nLLM spend: ${spent:.4f}{cap}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="app-intel", description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)

    p = subcommands.add_parser(
        "discover", help="Look up each app in the list and queue versions not seen before"
    )
    p.set_defaults(handler=_discover)

    p = subcommands.add_parser("acquire", help="Download the APK of every queued version")
    p.set_defaults(handler=_acquire)

    p = subcommands.add_parser("analyze", help="Decompile every downloaded APK and store its facts")
    p.set_defaults(handler=_analyze)

    p = subcommands.add_parser(
        "index", help="Build the Tier 2 deep index (call graph & line map) for analyzed APKs"
    )
    p.add_argument("package", nargs="?", help="Optional package name to index")
    p.add_argument("--force", action="store_true", help="Re-index versions that are already indexed")
    p.set_defaults(handler=_index)

    p = subcommands.add_parser("search", help="Search an app's decompiled source with ripgrep")
    p.add_argument("package", help="Google Play package name")
    p.add_argument("pattern", help="Regex or literal pattern")
    p.add_argument("--version", help="Specific version_name (defaults to latest analyzed)")
    p.add_argument("-i", "--ignore-case", action="store_true", help="Case-insensitive match")
    p.add_argument("-F", "--fixed-strings", action="store_true", help="Treat pattern as literal text")
    p.add_argument("--glob", help="Include/exclude file glob passed to ripgrep")
    p.add_argument("--limit", type=int, default=100, help="Maximum matches to return")
    p.set_defaults(handler=_search)

    for cmd_name, handler, help_text in (
        ("callers", _callers, "Find callers of a method in the indexed call graph"),
        ("callees", _callees, "Find methods called by a method in the indexed call graph"),
    ):
        p = subcommands.add_parser(cmd_name, help=help_text)
        p.add_argument("package", help="Google Play package name")
        p.add_argument("target", help="Method query (pkg.Cls.method(Desc), Cls.method, or method)")
        p.add_argument("--version", help="Specific version_name (defaults to latest analyzed)")
        p.add_argument("--depth", type=int, default=1, help="Traversal depth")
        p.add_argument("--limit", type=int, default=50, help="Maximum hops to return")
        p.set_defaults(handler=handler)

    p = subcommands.add_parser("ask", help="Ask an LLM how an app implements something (with verified file:line citations)")
    p.add_argument("package", help="Google Play package name")
    p.add_argument("question", help="Question about the app's implementation")
    p.add_argument("--version", help="Specific version_name (defaults to latest analyzed)")
    p.add_argument("--model", help="Override the primary model")
    p.add_argument("--escalate-model", help="Override the escalation model")
    p.add_argument("--no-escalate", action="store_true", help="Disable automatic escalation on citation failure")
    p.add_argument("--budget", type=float, help="Override hard cumulative LLM spend cap in USD")
    p.set_defaults(handler=_ask)

    p = subcommands.add_parser("eval", help="Run a ground-truth question set against `ask` and report score & cost")
    p.add_argument("file", nargs="?", default="eval/questions.json", help="Path to JSON question set")
    p.add_argument("--package", help="Filter to a single package name")
    p.add_argument("--limit", type=int, help="Run only the first N questions")
    p.add_argument("--model", help="Override the primary model")
    p.add_argument("--escalate-model", help="Override the escalation model")
    p.add_argument("--no-escalate", action="store_true", help="Disable automatic escalation")
    p.add_argument("--budget", type=float, help="Override hard cumulative LLM spend cap in USD")
    p.set_defaults(handler=_eval)

    p = subcommands.add_parser(
        "summarize",
        help="Summarize an app's meaningful source files with an LLM and embed them for semantic_search",
    )
    p.add_argument("package")
    p.add_argument("--version", help="Version name (default: newest analyzed)")
    p.add_argument("--estimate", action="store_true", help="Only print the file count and projected cost")
    p.add_argument("--limit", type=int, help="Summarize at most N files")
    p.add_argument("--prefix", help="Only files whose path starts with this, e.g. com/example/app/")
    p.add_argument("--model", help="Override the summarizing model")
    p.add_argument("--budget", type=float, help="Override hard cumulative LLM spend cap in USD")
    p.add_argument(
        "--workers",
        type=int,
        default=6,
        help="Parallel LLM requests (default 6); use 1 when the provider rate-limits bursts",
    )
    p.set_defaults(handler=_summarize)

    p = subcommands.add_parser("status", help="Show every known version and where it stands")
    p.set_defaults(handler=_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    settings = load_settings()
    with psycopg.connect(settings.database_url) as conn:
        db.init(conn)
        conn.commit()
        return args.handler(conn, settings, args)

