# Class summaries and semantic search: design

Date: 2026-12-22. Branch: `pilot`.

## Goal

Give Ask a `semantic_search` tool so it can find code by meaning in apps whose
class names are meaningless (`a.b.c`). Success: rerunning `keep-01` and
`auth-01` improves, and the obfuscated-app eval pass rate rises above the
current 1 of 4 (measured 2026-12-22, `--no-escalate`, flash-lite).

## Scope decisions (made with the user)

- **Filtered files**, not every class. Authenticator has 8,434 classes, Keep
  17,063 and Duolingo 63,621; summarizing everything would use the whole $5
  prepaid balance on one app.
- **Local embeddings** with fastembed (`BAAI/bge-small-en-v1.5`, 384 dims): free,
  no key, matches the README plan.

## Unit of work

The unit is the **source file**, so inner classes stay with their outer class.
Files come from the `classes` table (`version_id, name, file`), grouped by
`file`; the outer class is the name without a `$` suffix.

Filters, applied before any model call:

- skip files under 500 characters or under 15 lines;
- skip generated code: class simple names `R`, `R$*`, `BuildConfig`, ending in
  `Binding`, `Directions` or `Args`, and any path containing `/databinding/`;
- send at most 6,000 characters per file: the first 4,500 characters plus a
  list of the remaining method signatures, trimmed to fit.

## Components

1. `summarize.py`
   - `select_files(conn, sources_root, version) -> list[FileJob]` applies the
     filters and skips files that already have a summary (resumable).
   - `pack(jobs, max_chars=12_000)` groups small files into one request.
   - `summarize_version(conn, sources_root, model, version, *, model_name,
     budget_usd, limit, workers=6, embedder=None) -> SummarizeReport` runs the
     requests in a thread pool (each worker with its own model session; DB
     writes on the calling thread), parses the JSON reply
     `[{"file": ..., "suggested_name": ..., "summary": ...}]`, retries failed
     batches one file at a time, then embeds new rows.
   - Every call is recorded in `llm_usage` with `kind='summarize'`; the existing
     budget cap applies. A budget stop ends the run cleanly with progress saved.
   - `estimate(conn, sources_root, version) -> Estimate` returns file count,
     characters and projected cost without calling the model.
2. `embeddings.py`: `Embedder` protocol (`dim`, `embed(texts) -> list[list[float]]`)
   and `FastEmbedEmbedder`. Tests use a deterministic fake.
3. Schema: `class_summaries(version_id, file, class_name, suggested_name,
   summary, model, embedding vector(384), created_at)`, primary key
   `(version_id, file)`, HNSW index on `embedding vector_cosine_ops`.
4. Ask tool `semantic_search(query, limit=8)`: embeds the query, returns file,
   class name, suggested name, summary and similarity. If no summaries exist for
   the version it says to run `app-intel summarize <package>`. The system prompt
   tells the model to `read_file` before citing; the citation check is unchanged.
5. CLI: `app-intel summarize <package> [--version V] [--estimate] [--limit N]
   [--budget X] [--model M]`.

## Provider

The summarizer uses the `AskModel` interface with no tools, so it works with
Gemini or Groq. Default model: the configured ask model (flash-lite).

## Errors

- Budget reached: stop, keep saved rows, report counts.
- Unparseable reply: retry the files one at a time; if still bad, skip and count
  them in the report.
- No summaries yet: `semantic_search` returns a plain instruction, not an error.
- Embedding model missing: fastembed downloads it once; failure raises a clear
  message naming the model.

## Testing

Fake model and fake embedder; the real Postgres test database for the vector
table and search. Unit tests for filters, truncation, packing, JSON parsing and
the retry path. Then a real run: `--estimate` on Authenticator, the run itself,
and the obfuscated-app eval.

## Out of scope

Re-summarizing when a version changes, method-level or call-graph summaries, a
UI for summaries, and a re-embedding migration if the model changes.
