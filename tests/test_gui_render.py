from app_intel.ask import AskResult, ToolCallRecord
from app_intel.citations import Citation, CitationReport
from app_intel.gui.render import escape_markdown, link_citations, status_line


def _ok(file, line, end=None):
    return Citation(file=file, line=line, end_line=end, valid=True)


def _bad(file, line, reason="line out of range"):
    return Citation(file=file, line=line, end_line=None, valid=False, reason=reason)


def test_verified_citation_becomes_cite_link():
    report = CitationReport(verified=[_ok("a/B.java", 3)], invalid=[])
    out = link_citations("See `a/B.java:3` now", report, "abc123")
    assert out == "See [`a/B.java:3`](cite:abc123/a/B.java#3) now"


def test_citation_without_backticks_is_linked_too():
    report = CitationReport(verified=[_ok("a/B.java", 3)], invalid=[])
    out = link_citations("See a/B.java:3.", report, "abc123")
    assert out == "See [`a/B.java:3`](cite:abc123/a/B.java#3)."


def test_invalid_citation_is_struck_through():
    report = CitationReport(verified=[], invalid=[_bad("a/B.java", 99)])
    out = link_citations("Look at `a/B.java:99`.", report, "abc123")
    assert out == "Look at ~~`a/B.java:99`~~ ⚠."


def test_range_links_to_first_line_and_longer_label_wins():
    report = CitationReport(verified=[_ok("a/B.java", 1), _ok("a/B.java", 1, 3)], invalid=[])
    out = link_citations("`a/B.java:1-3` and `a/B.java:1`", report, "abc123")
    assert out == (
        "[`a/B.java:1-3`](cite:abc123/a/B.java#1) and [`a/B.java:1`](cite:abc123/a/B.java#1)"
    )


def test_text_without_citations_is_unchanged():
    report = CitationReport(verified=[], invalid=[])
    assert link_citations("nothing here", report, "abc123") == "nothing here"


def test_escape_markdown_neutralises_formatting():
    assert escape_markdown("a *b* `c` #d") == r"a \*b\* \`c\` \#d"


def test_status_line_matches_the_cli_format():
    result = AskResult(
        package="p",
        version_name="1.0",
        question="q",
        answer="a",
        model_used="gemini-2.5-pro",
        escalated=True,
        citations=CitationReport(verified=[_ok("a/B.java", 3)], invalid=[_bad("x.java", 1)]),
        tool_calls=[ToolCallRecord("search_code", {}, "s")],
        input_tokens=1000,
        output_tokens=50,
        estimated_cost_usd=0.01234,
        elapsed_sec=12.34,
    )
    assert status_line(result) == (
        "gemini-2.5-pro (escalated) | 1 tool calls | 2 citations (1 verified, 1 invalid) | "
        "1000 in / 50 out | $0.0123 | 12.3s"
    )
