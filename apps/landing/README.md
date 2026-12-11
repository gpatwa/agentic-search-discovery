# Landing page (draft)

> **Draft. Not approved for public use.** The page carries the same banner. It is a repository file and is not
> deployed anywhere; hosting, domain and deployment are the owner's decisions.

A static page: `index.html` and `styles.css`. No build step, no packages, no external fonts, scripts or trackers. The
copy comes from [`docs/gtm/POSITIONING.md`](../../docs/gtm/POSITIONING.md) (sections 1 and 3, what is built today),
the [README](../../README.md) and the [quickstart](../../docs/QUICKSTART.md).

## Preview locally

Serve the repository root, so the links to `../../docs/` resolve:

```bash
python3 -m http.server 8765 --bind 127.0.0.1
```

Then open <http://127.0.0.1:8765/apps/landing/>. Stop the server with Ctrl+C.

## Links

- Feature cards and "Read the docs" link to Markdown files in this repository (`docs/CATALOG_API.md`,
  `docs/QUICKSTART.md`, `README.md`, `LICENSE`), by relative path.
- "Get started" links to the quickstart and "Read the API reference" to the catalogue API reference, both by relative
  path. There is no link to `/signup`: for a self-run launch there is no hosted sign-up, so the page only says in text
  that each install includes a sign-up page (`/signup` in `apps/discovery-web`, merged in PR #75).

## Left out until the owner approves each

| Left out | Why |
|---|---|
| Benchmark numbers (WANDS, ESCI, TREC nDCG@10) | Those datasets are for internal evaluation only and are never shown to customers (positioning doc, section 5). |
| Prices and pricing model | No price or model is chosen; section 6 lists options only. |
| Competitor comparison table | Needs a decision on public use and re-verification before each publication (open decision 7). |
| Customer logos or quotes | There are no customers yet; the ideal-customer profiles are untested hypotheses. |
| Japanese and CJK support as a selling point | Fusion results in Japanese are mixed and Chinese is not benchmarked (open decision 9). |
| "AI search" or "agentic" as a feature | Nothing agentic ships today; "agentic" appears in the name and in roadmap notes only (decision 2, 2026-12-11: keep the name; the copy leads with the merchandising and analytics layer). |
| Scale, performance or relevance-quality claims | Only small catalogues on single hosts were tested; no comparison against a competitor's engine was measured. |
| Prices, support terms, SLA or a managed service as available | Decision 5 (2026-12-11): self-run first. The page says only that optional paid support is planned and a managed service may come later; none is available. |

Decisions applied on 2026-12-11 (positioning doc, section 7): the public name "Agentic Search Discovery" is kept, and
the copy leads with the merchandising and analytics layer, after the landscape research in section 4b (2); the first
customer is Hypothesis B, teams on OpenSearch or keeping data in their own environment, still untested (4); and
hosting is self-run first (5). Decisions 1, 3, 6, 7, 8 and 9 stay open.
