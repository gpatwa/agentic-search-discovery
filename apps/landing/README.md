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
- "Sign up" links to `/signup`. That route belongs to `apps/discovery-web` and is not on `main` yet: it is in pull
  request #75, which waits for the owner's security review. Until it merges, and until this page is served from the
  same origin as the web app, the link has nothing behind it (a local preview shows a 404).

## Left out until the owner approves each

| Left out | Why |
|---|---|
| Benchmark numbers (WANDS, ESCI, TREC nDCG@10) | Those datasets are for internal evaluation only and are never shown to customers (positioning doc, section 5). |
| Prices and pricing model | No price or model is chosen; section 6 lists options only. |
| Competitor comparison table | Needs a decision on public use and re-verification before each publication (open decision 7). |
| Customer logos or quotes | There are no customers yet; the ideal-customer profiles are untested hypotheses. |
| Japanese and CJK support as a selling point | Fusion results in Japanese are mixed and Chinese is not benchmarked (open decision 9). |
| "AI search" or "agentic" as a feature | Nothing agentic ships today; "agentic" appears only as a roadmap note (open decision 2). |
| Scale, performance or relevance-quality claims | Only small catalogues on single hosts were tested; no comparison against a competitor's engine was measured. |
| Any hosted or managed service wording | No hosted service exists; the page says you run it yourself. |

The product name is the repository name, `agentic-search-discovery`. Whether the public name keeps "agentic" is open
decision 2 in the positioning doc.
