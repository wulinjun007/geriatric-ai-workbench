# Evidence JSON schema (one file per repo: OWNER__REPO.json)

Every `evidence` object: {"url": "<real URL or path@sha>", "quote": "<verbatim quote ≤50 words>"} or null.
Never guess. Unverified => null + "待核验" in notes. Retrieval date: 2026-12-13 (UTC).

## Rules of work
- Sources: ONLY the repo's own README, docs folder / official docs site, source code, releases. No blogs, no third-party summaries.
- `gh` CLI is authenticated. Prefer: `gh api repos/O/R/readme --jq .content | base64 -d | head -c 20000`, `gh api repos/O/R/releases/latest --jq '{tag:.tag_name,date:.published_at}'`, `gh api repos/O/R/license --jq '.license.name, .download_url'`, `gh search code "<phrase>" --repo O/R --limit 5 --json path,url --jq '.[]|[.path,.url]|@tsv'`.
- Economy: never print a whole file. Pipe through `head -c 3000`. Keep every tool output under ~4KB. Do NOT launch any browser (no Playwright, no Chrome, no browser-use). Do not clone, install or run the software.
- Write each repo's JSON file IMMEDIATELY after verifying that repo, before starting the next one. Partial progress must persist on disk.

## JSON
{
  "repo": "owner/name",
  "retrieved_utc": "2026-12-13T..Z",
  "version_verified": {"release_tag": "...", "release_date": "YYYY-MM-DD", "commit_sha": "...", "url": "..."},
  "license": {"name": "<exact name as written in LICENSE>", "osi_approved": true|false, "restrictions": "...", "evidence_url": "..."},
  "client_runtime": {"value": "...", "evidence": {...}},
  "inference": {"value": "...", "evidence": {...}},
  "storage": {"value": "...", "evidence": {...}},
  "model_switch": {
    "manual": {"supported": true|false|null, "mechanism": "...", "evidence": {...}},
    "per_task_routing": {"supported": true|false|null, "mechanism": "...", "evidence": {...}},
    "multi_agent": {"supported": true|false|null, "mechanism": "...English control/API names...", "evidence": {...}}
  },
  "tracing": {"supported": true|false|null, "value": "...", "evidence": {...}},
  "recovery": {"retry": "...", "timeout": "...", "checkpoint_resume": "...", "evidence": {...}, "evidence2": {...}, "evidence3": {...}},
  "human_review": {"supported": true|false|null, "value": "...", "evidence": {...}},
  "validation_schema": {"supported": true|false|null, "value": "...", "evidence": {...}},
  "citations": {"supported": true|false|null, "value": "...", "evidence": {...}},
  "knowledge_or_tools": {"supported": true|false|null, "value": "...", "evidence": {...}},
  "screenshots": [{"url": "<direct image url>", "shows": "...", "referenced_at": "<url of page/readme>", "note": "..."}],
  "trial": {"feasibility": "easy|medium|hard", "install": "<exact command from docs>", "requirements": "...", "runs_without_api_key": true|false|null, "notes": "..."},
  "borrow": "<one Chinese paragraph ≤120 chars: most transferable mechanism>",
  "caveats": {"value": "...", "evidence": {...}},
  "notes": "..."
}

## Field guide
1. version_verified — latest release tag + date; and/or a commit sha you actually read files at.
2. license — GitHub shows NOASSERTION for custom licenses: read the LICENSE file, name it exactly, note real restrictions (branding clause, user/worker limits, multi-tenant SaaS ban, "fair-code", AGPL obligations) and whether OSI-approved.
3. client_runtime — where the UI/client runs: self-hosted web UI, desktop app, CLI, or in-process SDK (and what any dev UI shows).
4. inference — where model inference happens: remote providers and local runtimes (Ollama, llama.cpp, vLLM, Xinference, LM Studio…). For non-runtime tools: which providers/frameworks they can trace or test.
5. storage — where raw inputs, conversations, artifacts, checkpoints, traces are stored (paths, DB, docker volumes).
6. model_switch — (a) manual model switching; (b) automatic per-task/per-step routing (router, fallback, per-node model config); (c) multi-agent collaboration: exact mechanism name (handoff / subgraph / subagent / crew / team / Agent node…) and how state passes between agents.
7. tracing — per-step execution trace/log with inputs & outputs; where it is shown/stored; export formats.
8. recovery — retry policy, timeout config, checkpointing, pause/interrupt/resume, replay, idempotency, durable-execution integrations. Exact API names. Say plainly when there is none.
9. human_review — human approval / interrupt / annotation queue / review UI.
10. validation_schema — structured output / JSON schema / Pydantic validation / assertion types.
11. citations — citation or source grounding of outputs.
12. knowledge_or_tools — RAG / knowledge base / tools / MCP / plugins / datasets / red-team plugins.
13. screenshots — up to 4 OFFICIAL images that best show "model configuration, task orchestration/canvas, execution log/trace, human review". Direct image URL + what the surrounding text says it shows + page where referenced. Prefer raw.githubusercontent.com. Do not download.
14. trial — exact install command from docs, requirements, whether it runs with only Ollama and no paid API key.
15. borrow — one Chinese paragraph (≤120 chars): the single most transferable mechanism for someone building their own workbench.
16. caveats — verifiable security incidents, deprecations, archived status, breaking changes, license changes (with URL).
