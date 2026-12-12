# Landing page

The page itself now lives in [`apps/discovery-web/public/welcome/`](../discovery-web/public/welcome/) (`index.html`
and `styles.css`), so the web app's Docker build, whose context is `apps/discovery-web`, can ship it. This folder
keeps the notes on what the page may and may not say.

It is served by the web app on the same origin, at **`/welcome/`** (`/welcome` redirects there), next to the demo at
`/` and the sign-up page at `/signup`. "Sign up" links to `/signup`; the docs links point to the files on GitHub
(`blob/main`), because the repository's `docs/` folder is not part of the web image. Nothing is deployed: the owner's
decision on 2026-12-11 is local only for now, with no Azure. The chosen hostname is `discovery.koraiq.dev`
(positioning doc, decision 13), but no DNS or hosting is set up. The page keeps `noindex` until they decide
otherwise.

## Preview

```bash
cd apps/discovery-web && npm run dev      # then open http://localhost:5173/welcome/
docker build -t discovery-web apps/discovery-web   # the nginx image serves it as well
```

## Approved on 2026-12-11

The draft banner is gone. The page now makes only claims about built features, each traceable to a merged PR or doc:
merchandising and synonyms (PR #63), analytics and UBI events (PR #71), zero-result rewrites (PR #65), hybrid search,
facets (PR #66), the catalogue API and quickstart (PR #73, `docs/CATALOG_API.md`), sign-up (PR #75, `/signup`), and
"model use is optional and off by default". It leads with merchandising and analytics and calls the engine "our core
search engine" (PRs #80, #81). Pricing model only, no numbers: "Free tier, then usage-based. Pricing not yet published."

## Still left out

| Left out | Why |
|---|---|
| Benchmark numbers (WANDS, ESCI, TREC nDCG@10) | Those datasets are for internal evaluation only and are never shown to customers (positioning doc, section 5). |
| Prices | The model is chosen (free tier plus usage); no price is. |
| Competitor comparison table or names | Needs a decision on public use and re-verification before each publication (open decision 7). |
| Customer logos or quotes | There are no customers yet. |
| Japanese and CJK support as a selling point | Fusion results in Japanese are mixed and Chinese is not benchmarked (open decision 9). |
| "AI search" or "agentic" as a feature | Nothing agentic ships today; the page says only that the name is the roadmap. |
| Scale, performance or relevance-quality claims | Only small catalogues on single hosts were tested. |
| Hosted or managed service, paid support, SLA | Self-run first (decision 5); none is available. |

## Content-Security-Policy

The web app's nginx sends a CSP, `nosniff` and `Referrer-Policy: no-referrer`; the page uses no inline script or style,
so it needs no exception. See `apps/discovery-web/nginx.conf.template` and the Dockerfile.
