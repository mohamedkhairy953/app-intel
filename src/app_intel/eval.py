"""Run a ground-truth question set against `ask_app` and score accuracy, citations, and cost."""

import json
from dataclasses import dataclass, field
from pathlib import Path

import psycopg

from app_intel.ask import AskModel, AskResult, ask_app
from app_intel.budget import BudgetExceededError
from app_intel.search import CodeSearcher


@dataclass(frozen=True)
class EvalQuestion:
    id: str
    package: str
    question: str
    expected_files: tuple[str, ...] = ()
    expected_keywords: tuple[str, ...] = ()
    version_name: str | None = None


@dataclass(frozen=True)
class EvalCaseResult:
    question: EvalQuestion
    ask_result: AskResult | None
    passed: bool
    citations_valid: bool
    matched_expected_file: bool
    matched_keywords: bool
    error: str | None = None


@dataclass
class EvalReport:
    cases: list[EvalCaseResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.cases)

    @property
    def passed(self) -> int:
        return sum(1 for c in self.cases if c.passed)

    @property
    def citation_pass(self) -> int:
        return sum(1 for c in self.cases if c.citations_valid)

    @property
    def total_input_tokens(self) -> int:
        return sum(c.ask_result.input_tokens for c in self.cases if c.ask_result)

    @property
    def total_output_tokens(self) -> int:
        return sum(c.ask_result.output_tokens for c in self.cases if c.ask_result)

    @property
    def total_cost_usd(self) -> float:
        return sum(c.ask_result.estimated_cost_usd for c in self.cases if c.ask_result)


def load_questions(path: Path) -> list[EvalQuestion]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    items = raw.get("questions", raw) if isinstance(raw, dict) else raw
    questions: list[EvalQuestion] = []
    for idx, item in enumerate(items, start=1):
        questions.append(
            EvalQuestion(
                id=str(item.get("id", f"q{idx:02d}")),
                package=item["package"],
                question=item["question"],
                expected_files=tuple(item.get("expected_files", ())),
                expected_keywords=tuple(item.get("expected_keywords", ())),
                version_name=item.get("version_name"),
            )
        )
    return questions


def evaluate_case(q: EvalQuestion, result: AskResult) -> EvalCaseResult:
    citations_valid = result.citations.all_valid
    cited_files = [c.file.lower() for c in result.citations.verified]
    answer_lower = result.answer.lower()

    if q.expected_files:
        matched_file = any(
            any(exp.lower() in f for f in cited_files) for exp in q.expected_files
        )
    else:
        matched_file = True

    if q.expected_keywords:
        matched_kw = all(kw.lower() in answer_lower for kw in q.expected_keywords)
    else:
        matched_kw = True

    passed = citations_valid and matched_file and matched_kw
    return EvalCaseResult(
        question=q,
        ask_result=result,
        passed=passed,
        citations_valid=citations_valid,
        matched_expected_file=matched_file,
        matched_keywords=matched_kw,
    )


def run_eval(
    conn: psycopg.Connection,
    sources_root: Path,
    searcher: CodeSearcher,
    model: AskModel,
    questions: list[EvalQuestion],
    *,
    model_name: str = "gemini-3.5-flash-lite",
    escalate_model: str | None = "gemini-3.5-flash",
    budget_usd: float | None = None,
) -> EvalReport:
    report = EvalReport()
    for q in questions:
        try:
            res = ask_app(
                conn,
                sources_root,
                searcher,
                model,
                q.package,
                q.question,
                version_name=q.version_name,
                model_name=model_name,
                escalate_model=escalate_model,
                budget_usd=budget_usd,
            )
        except BudgetExceededError as exc:
            report.cases.append(
                EvalCaseResult(
                    question=q,
                    ask_result=None,
                    passed=False,
                    citations_valid=False,
                    matched_expected_file=False,
                    matched_keywords=False,
                    error=str(exc),
                )
            )
            break
        except Exception as exc:
            report.cases.append(
                EvalCaseResult(
                    question=q,
                    ask_result=None,
                    passed=False,
                    citations_valid=False,
                    matched_expected_file=False,
                    matched_keywords=False,
                    error=str(exc),
                )
            )
            continue
        report.cases.append(evaluate_case(q, res))
    return report
