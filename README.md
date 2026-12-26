# App Intel

Crawl Android apps every month, decompile them, store each app's source code,
and let analysts ask an LLM how any app implements something. Answers point to
the exact source location (`file:line`).

**Status:** pilot in progress. Discover, Acquire, Analyze, code search, the call graph and Ask (CLI and desktop app) work end to end; LLM summaries and embeddings work per app (`summarize`). The eval scores 26 of 31 questions, 13 of 15 on obfuscated apps (see [Pilot results](#pilot-results-2026-12-26)). Authenticator, Keep and Duolingo's own package are summarized, and 58% of Duolingo's obfuscated `defpackage/` code; the five open-source apps are not. Gemini is blocked until the project's $20 monthly spend cap resets or is raised.
**Full design:** [`docs/system-design.html`](docs/system-design.html), with the
architecture diagram, technologies, capacity estimates and risks.

## Running the pilot

Needs Python 3.12+ with [uv](https://docs.astral.sh/uv/), a local PostgreSQL,
Java 11+, and [apkeep](https://github.com/EFForg/apkeep),
[jadx](https://github.com/skylot/jadx), and
[ripgrep](https://github.com/BurntSushi/ripgrep) (`rg`) on the PATH.

```
uv sync
uv run app-intel discover                            # look up each app in apps.txt, queue versions not seen before
uv run app-intel acquire                             # download queued versions, store each APK under its sha256
uv run app-intel analyze                             # decompile each APK, keep the app's own source, store its facts
uv run app-intel index [package]                     # build the Tier 2 DEX call graph and Java file:line map
uv run app-intel search <package> <pattern>          # ripgrep the app's decompiled source
uv run app-intel callers <package> <target>          # find static callers (with inferred override/creation hops)
uv run app-intel callees <package> <target>          # find static callees
uv run app-intel status                              # list every known version and where it stands
uv run app-intel ask <package> "<question>"          # ask how an app implements something (needs a Gemini key)
uv run app-intel eval                                # score ask against eval/questions.json
uv run app-intel summarize <package> [--estimate] [--limit N] [--prefix P] [--workers N]   # LLM-summarize files + embed them; enables semantic_search
uv run app-intel-gui                                 # desktop window for ask: pick an app, type a question
uv run pytest                                        # tests; they use a separate app_intel_test database
```

- Ask talks to Groq (free tier, OpenAI-compatible API) when a key is saved in
  `%LOCALAPPDATA%\app-intel\secrets\groq.key` or set in `GROQ_API_KEY`, and to
  Gemini otherwise. Force one with `APP_INTEL_PROVIDER=groq|gemini`. Default
  Groq model: `openai/gpt-oss-120b`. `APP_INTEL_ASK_MODEL` overrides it.
- `apps.txt` lists the apps to follow, one Google Play package name per line.
- The pilot downloads APKs itself instead of using manual APK files as first
  planned. Downloads go through apkeep, from Google Play by default or from
  the APKPure mirror with `APP_INTEL_SOURCE=apk-pure`.
- Google Play needs an apkeep credentials file. It is kept outside the
  repository, by default at `%LOCALAPPDATA%\app-intel\secrets\apkeep.ini`.
- APKs are stored in `data/apks/`, which git ignores.
- Analyze decompiles with jadx and drops third-party library code, using the
  package prefixes in `src/app_intel/libraries.txt`. The app's own source goes
  to `data/sources/<first 16 hex of the APK sha256>/`.
- Facts go to PostgreSQL: `analyses` (version code, SDK levels, class counts),
  `permissions`, `components`, `sdks`, `urls`, `strings` and `classes`.
- Deep indexing parses `classes*.dex` directly and stores the class hierarchy,
  methods (with Java `file:line` locations), and call edges in `dex_classes`,
  `methods`, `call_edges`, and `deep_indexes`.
- All settings and their `APP_INTEL_*` variables (including `APP_INTEL_RG`) are
  in `src/app_intel/settings.py`.

| Stage | State |
|---|---|
| Discover | Working |
| Acquire | Working |
| Analyze, with facts in PostgreSQL | Working |
| Deep index — code search & call graph | Working |
| Ask (CLI `ask`, `eval`, and desktop app) | Working |
| Deep index — summaries & embeddings | Working, one app at a time (`app-intel summarize`). Done for Authenticator, Keep and Duolingo's `com/duolingo/` package; Duolingo's `defpackage/` 58% done |

## Pilot results (2026-12-26)

Models: Gemini 3.5 Flash-Lite, escalating to Gemini 3.5 Flash. The pilot has
not run on Claude Haiku 5.5 yet. Costs are this project's own estimates from
token counts (`llm_usage`), priced on the high side; they are not billing
figures.

**Ask, scored by `app-intel eval` on `eval/questions.json` (31 questions):**

| | Result |
|---|---|
| Passed | 26 of 31 |
| Answers with only valid citations | 31 of 31 |
| Open-source apps (Signal, Wikipedia, Telegram, K-9, Element) | 13 of 16 |
| Obfuscated apps (Authenticator, Keep, Duolingo) | 13 of 15 |
| Tokens for the whole run | 2.32M in, 30k out |
| Cost for the whole run | $1.43, about $0.046 a question |
| Answered by Flash-Lite alone (28 questions) | about $0.02 each |
| Escalated to Flash (3 questions) | $0.21 to $0.40 each |

The five failures, each re-asked once:

- `duolingo-02`: wrong. It said there is no local request queue; the code has
  `QueuedRequestDatabase`.
- `element-02`: shallow. It cited only manifest entries for the key-backup
  screens, not the crypto code.
- `duolingo-05`: failed on Flash-Lite, correct on the second try after
  escalating ($0.36).
- `signal-01`: correct on the second try, so the first failure was run-to-run
  variance.
- `wiki-03`: broadly correct, but answered from the MapLibre library's files
  rather than the app's own code.

A pass means the citations are valid, an expected file is cited and the
expected keywords appear. Nobody has read all 31 answers for correctness.

That run was made before Keep and Duolingo had summaries. Re-running their
11 questions afterwards scored 10 of 11, up from 9 of 11: `duolingo-02` now
passes, and `duolingo-05` still fails. Its answer is in `defpackage/`, which
has no summaries.

**Summaries (`app-intel summarize`, Flash-Lite):**

| App | Files summarized | Cost | Per 1,000 files |
|---|---|---|---|
| Authenticator | 5,535 of 5,535 | $1.90 | $0.34 |
| Keep | 11,585 of 11,586 | $4.30 | $0.37 |
| Duolingo, `com/duolingo/` | 7,390 of 7,391 | $3.42 | $0.46 |
| Duolingo, `defpackage/` | 21,253 of 36,432 | $7.60 | $0.36 |

- The Google project has a monthly spend cap. Runs stopped at the first cap
  of $5, then at $20 (`403 Spend cap breached`), which is where the
  `defpackage/` run ended. Rerunning `summarize` continues where it stopped
  once the cap resets on the 1st or is raised.
- `summarize` waits and retries on a rate-limit error (30 s, then 1, 2, 4 and
  8 minutes) before giving up, and `--workers N` sets how many requests run
  in parallel.
- Not summarized yet: 15,179 Duolingo `defpackage/` files (about $5.50 at the
  measured rate), Duolingo's bundled third-party code, and the five
  open-source apps (about $27 together by the tool's estimate).
- This project's cost figures are estimates. Against Google's spend page they
  ran high while Ask dominated ($7.11 here for $5.08 there) and low for the
  last summarize run ($7.60 here for about $8.90 there).
- Spot check of 10 random Authenticator summaries against the source: all 10
  describe the code's structure correctly; 3 add a domain label the file does
  not support (for example "memory monitor" for a class that only cancels two
  scheduled tasks).

**Storage, for 9 app versions of 8 apps:**

| | Size |
|---|---|
| APKs | 467 MB |
| Decompiled source, app's own code only | 1,135 MB |
| PostgreSQL | 1.43 GB, of which `call_edges` 658 MB and `methods` 637 MB |

**LLM spend so far:** $20.99 by this project's own estimate; Google's cap of $20 for December is used up. The local cap was raised per run with `--budget`; the default is still $15.

## What we're building

```
Discover → Acquire → Analyze → Facts store       (every app, every month, no LLM)
                        │
                        └─ promote ─→ Deep index ←─ tool calls ─→ Ask
                                     (watchlist + apps someone asks about)
```

1. **Discover:** find apps, refresh their store metadata, detect new versions.
2. **Acquire:** download the APKs of new versions and store them by sha256.
3. **Analyze:**
   - decompile to source with jadx;
   - strip third-party library code using a list of known library packages;
   - extract manifest, permissions, strings and URLs.
4. **Facts store:** per-app facts in PostgreSQL, cross-app facts in
   ClickHouse, and the decompiled source archived in S3.
5. **Deep index**, built only for watchlist apps and apps someone asks about:
   - code search;
   - call graph;
   - per-class LLM summaries, including suggested names for obfuscated
     classes;
   - embeddings.
6. **Ask:** an agent loop answers questions using tools over the index:
   - `semantic_search`, `search_code`, `read_class`
   - `find_callers` / `find_callees`
   - `get_manifest`, `query_facts`

   Every cited `file:line` is checked automatically. Hard questions are
   escalated to a stronger model.

## Key decisions

- **Index in tiers.** Facts and the decompiled source are kept for every app.
  The LLM-built deep index is made only for a watchlist (about 20k apps) and
  for apps someone asks about. Doing it for all ~2M apps would cost about
  $200k per pass; the watchlist costs about $2–3k, and after that only changed
  classes are re-summarized. *(Estimates.)*
- **An agent that searches the code itself, not plain vector RAG.**
  Obfuscated names and features spread over many files make "top-5 similar
  chunks" retrieval unreliable.
- **Summarize obfuscated code with suggested names** (for example `a.b.c` →
  `ChatSocketManager`). Embedding these summaries is what makes the code
  searchable by meaning.
- **Models:**
  - open-source embedding model, run locally;
  - summaries from a local coding model (vLLM) or Claude Haiku 5.5 through
    the Batch API, to be decided in the pilot;
  - questions answered by Claude Haiku 5.5, escalating to Sonnet 5.5 or
    Opus 5.5.

## Technology stack (production target)

| Area | Technology |
|---|---|
| Orchestration | Temporal |
| Discovery | Python + google-play-scraper, PostgreSQL |
| Acquire | apkeep-based workers, account pool + proxies, Vault, Redis rate limits, S3 |
| Analyze | jadx, apktool, androguard on EKS + Karpenter spot nodes |
| Facts | PostgreSQL, ClickHouse, S3 (source archive) |
| Deep index | Zoekt, call graph in PostgreSQL, vLLM or Claude Haiku 5.5 Batch, Hugging Face TEI → Qdrant |
| Ask | FastAPI + Anthropic Python SDK, Next.js UI + SSO |
| Platform | Terraform, Prometheus/Grafana, OpenTelemetry, Langfuse |

## Capacity estimates (to be replaced with pilot measurements)

- About 2M apps, which is about 67k apps a day for one full pass a month.
- About 150 spot vCPUs for decompiling.
- Per full snapshot: about 60 TB of APKs and about 6 TB of decompiled source.
- Cost per question: about $0.01–0.03 on Haiku 5.5, about $0.15–1.50 when
  escalated.

## Risks

- Automated Google Play downloads break Google's Terms of Service, and accounts
  get banned at volume. Alternatives: mirrors, or AndroZoo for research.
- Keep decompiled code internal; never copy it into products or reuse secrets
  found in it. Get legal sign-off on scope.
- Decompiled code is sent to the LLM provider, so check the API's
  data-retention terms.
- Packed apps, Flutter apps and native code decompile poorly.
- iOS is out of scope: App Store binaries are encrypted.

## Next step: pilot

- **Scope:** a minimal version of the real pipeline on one machine, for 5–10
  chosen apps (including heavily obfuscated ones):
  - jadx with library stripping
  - ripgrep instead of Zoekt
  - PostgreSQL + pgvector
  - a local embedding model
  - the agent loop on Claude Haiku 5.5, with escalation
- **Success:** correct, verifiable answers to 20–30 real questions with known
  answers, plus measured tokens and cost per app and per question.

**Needed to start:**
- the list of apps;
- an Anthropic API key;
- a machine with Java 11+ for jadx.

## Open questions

1. How many apps a month, and which ones (all apps, a category, top charts)?
2. Where will it run (AWS, GCP, our own servers)?
3. Local GPU models or Claude Haiku 5.5 Batch for summaries?
4. Who asks the questions: analysts in a chat UI, or automated reports?
