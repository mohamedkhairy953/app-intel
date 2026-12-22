# App Intel

Crawl Android apps every month, decompile them, store each app's source code,
and let analysts ask an LLM how any app implements something. Answers point to
the exact source location (`file:line`).

**Status:** pilot in progress. Discover, Acquire, Analyze, code search, the call graph and Ask (CLI and desktop app) work end to end; LLM summaries and embeddings work per app (`summarize`); a real quality check on obfuscated apps is next.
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
uv run app-intel summarize <package> [--estimate] [--limit N] [--prefix P]   # LLM-summarize files + embed them; enables semantic_search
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
| Deep index — summaries & embeddings | Working, one app at a time (`app-intel summarize`) |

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
