# Claude Code Handoff: agentic-search-discovery

Updated: 2026-12-01. Supersedes the 2026-11-10 extraction note (history is in `git log`).

## Read first

`CLAUDE.md` (rules), `docs/DISCOVERY_ARCHITECTURE.md` (components), `docs/DISCOVERY_STATUS.md` (top section is current),
`docs/DISCOVERY_LIVE_MODEL_CHAPTER_PLAN.md` (the intent-layer log with every number and its limits).

## State (from `origin/main` at `647fb7f`, after PR #19)

- No open PRs; the last CI runs on main passed (most recent 2026-11-13). Deploys are manual dispatch; the pilot last ran images `d95a10d` (2026-11-11). Not re-checked.
- Intent layer merged and OFF by default: `intent_provider=none`, `DISCOVERY_INTENT_SNAPSHOT_PATH` unset, `no_model=True`.
- Live model evidence: no measurable relevance gain on real ESCI (+0.009 nDCG@10, CI -0.026 to +0.041). Do not quote the
  golden-corpus +0.19.
- The ESCI files were kept only in a session scratch folder, which no longer exists (checked 2026-12-01). Rebuilding the benchmark means downloading again, which needs the owner's approval; data terms are unconfirmed. Never commit them.

## Human gates still open (never infer approval)

- Keep, change or retire the intent layer given the evidence.
- ESCI data terms; any hosted use of ESCI.
- README wording on model use: PR #19 replaced a stale sentence and the owner approved the merge; any further claim change is still the owner's call.
- Any deploy or cloud change; any serving use of model output; spend ceilings for live runs.

## Gotchas learned

- `ubuntu-latest` is Ubuntu 26.04; CI is pinned to `ubuntu-24.04`. Deploy, infra and VM workflows are not.
- The Azure CLI identity gets 401 on Azure OpenAI (Owner has no data-plane role); evaluations used the account key in
  process memory. Granting `Cognitive Services OpenAI User` is a cloud change that needs the owner's request.
- The shared safety policy does not redact emails or phone numbers.
- Never use `str.splitlines()` on product text (U+2028, U+0085).
- Live evaluation scripts refuse to run without `--confirm-live` and read keys only from a named environment variable.

## Next actions (owner chooses)

1. Decide the fate of the intent layer; if kept, the untried levers are a score threshold, a different prompt, a larger
   sample, and score-level fusion, each tuned on dev only.
2. Re-check what is live in Azure before any deploy conversation.
3. Confirm ESCI terms if the benchmark should continue.
