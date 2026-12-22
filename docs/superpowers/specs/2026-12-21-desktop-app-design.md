# App Intel Desktop: design

Date: 2026-12-21. Status: approved in conversation, pending written review.

## Goal

A Windows desktop app where an analyst picks an analyzed Android app, types a
question, and reads a text answer with verified `file:line` citations. It is
the first non-CLI interface to `ask`. Text in, text out only.

## Stack

PySide6 (Qt), in the existing Python project. The app calls
`app_intel.ask.ask_app` directly. There is no API server and no network layer.

## Window layout

- **Top bar:** app dropdown (packages that have an indexed analysis) and a
  version dropdown (defaults to the latest analyzed version).
- **Conversation area:** each question and its answer. Answers render as
  Markdown. Each question is independent; there are no follow-ups that
  carry context.
  - Verified citations are clickable and open a side pane showing that
    source file scrolled to the cited line.
  - Invalid citations are shown struck through with a warning mark, never hidden.
- **Input box:** Ctrl+Enter sends. A status line shows what the CLI prints:
  model, escalated or not, tool calls, citations (verified / invalid),
  tokens, cost in USD, elapsed seconds.

## Code layout

New package `src/app_intel/gui/`:

| File | Job |
|---|---|
| `worker.py` | Runs `ask_app` on a `QThread`. Opens its own database connection (psycopg connections are not thread-safe). Emits `finished(AskResult)` or `failed(str)`. |
| `window.py` | Main window, conversation view, app/version pickers. |
| `source_pane.py` | Read-only source viewer that highlights the cited line. |
| `render.py` | Citation linking and status line (pure functions, no Qt). |
| `app.py` | Entry point `main()`, exposed as the script `app-intel-gui` in `pyproject.toml`. |

Dependency added: `PySide6`. Dev dependency added: `pytest-qt`.

## Data flow

1. At startup the window reads analyzed packages and versions from the
   database using `load_settings()`.
2. On send, the window passes (package, version, question) to a new worker.
3. The worker builds the same objects `cli._ask` builds (ripgrep searcher,
   `GeminiAskModel`, escalation model, budget from settings) and calls
   `ask_app`.
4. The `AskResult` returns to the UI thread as a signal and is rendered.
   While a question is running the input is disabled and a busy indicator
   is shown.

To avoid duplicating `cli._ask`, the shared setup (key lookup, searcher,
model, escalation, budget) moves into one helper that both the CLI and the
worker use.

## Errors

All shown inline in the conversation. The app does not crash on any of them.

- Gemini key missing: message naming the key file path from settings.
- `AskError`, `BudgetExceededError`: the exception text.
- Database unreachable at startup: a notice that says to start PostgreSQL,
  with a Retry button. The pickers stay empty until it succeeds.
- Citation target file missing on disk: the pane shows a short error.

## Testing

- Unit tests for the worker and result formatting, using the existing fake
  `AskModel` from `tests/test_ask.py`.
- A few `pytest-qt` smoke tests: window opens with pickers filled, sending a
  question shows an answer, clicking a citation opens the pane at the line,
  an error shows inline.
- The existing 153 tests must keep passing.

## Out of scope

Chat history across restarts, token streaming, multi-turn context, an
installer or .exe, a settings screen, running discover/acquire/analyze from
the app.
