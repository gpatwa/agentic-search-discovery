# Landing page

A static site, built for Cloudflare Pages (output directory `apps/landing`, no build command): `index.html`,
`styles.css`, `console-preview.webp`, `404.html`, `robots.txt`, `sitemap.xml`, `llms.txt` and `_headers` (CSP, `nosniff`, `Referrer-Policy`,
HSTS). **Live at `https://discovery.koraiq.dev`:** every merge to `main` that changes this folder deploys it
(`.github/workflows/landing-deploy.yml`, [`docs/CLOUDFLARE_LANDING.md`](../../docs/CLOUDFLARE_LANDING.md)). Nothing is hosted: the Cloudflare page's calls to action are
"Run it yourself" ([`docs/SELF_RUN.md`](../../docs/SELF_RUN.md) on GitHub) and the docs, with no `/signup` link.

## One source, two copies

`apps/landing/index.html` and `styles.css` are the source of truth. The web app also serves the page at `/welcome/`
(next to the demo and `/signup`; the self-run stack's smoke test checks it), but its Docker build context is
`apps/discovery-web` and cannot see this folder, so that copy is committed in
`apps/discovery-web/public/welcome/` and **generated** (only `index.html`, `styles.css` and `console-preview.webp`; `robots.txt`, `sitemap.xml`
and `llms.txt` belong to the public site alone):

```bash
scripts/sync_landing.sh           # rewrite the in-app copy from apps/landing
scripts/sync_landing.sh --check   # exit 1 (with a diff) if it is out of date; CI runs this
```

Edit only `apps/landing/`, then run the script and commit both. The copies differ only in the three
`<!--cta:...-->` regions (nav button, hero and bottom buttons), which become "Sign up" (`/signup`) in the app; the
`<!--seo:robots-->` region (the canonical link), which becomes `<meta name="robots" content="noindex, nofollow">` in
the app so self-run installs do not compete with the public page; the `<!--public:...-->` regions (the design partner
contact), which the app leaves out; and a "generated" comment. Keep those markers when
editing.

## Preview

```bash
python3 -m http.server 8765 -d apps/landing    # then open http://localhost:8765/
```

`_headers` and `404.html` are applied by Cloudflare only; a local server shows neither.

## Indexing

Indexing is **on since 2026-12-15** (owner's approval). `index.html` has no robots meta and carries a canonical link,
a meta description, and Open Graph and Twitter tags. There is no `og:image`. `robots.txt` allows every crawler, lists
explicit `Allow: /` groups for the main search and AI crawlers, and names `sitemap.xml`. `llms.txt` summarises the
product and links the docs, under the same claim rules as the page. `404.html` and the in-app `/welcome/` copy stay
`noindex`. Neither `_headers` nor nginx sends an `X-Robots-Tag`. To turn indexing off again, see
`docs/CLOUDFLARE_LANDING.md`.

## Approved on 2026-12-11

The draft banner is gone. The page now makes only claims about built features, each traceable to a merged PR or doc:
merchandising and synonyms (PR #63), analytics and UBI events (PR #71), zero-result rewrites (PR #65), hybrid search,
facets (PR #66), the catalogue API and quickstart (PR #73, `docs/CATALOG_API.md`), sign-up (PR #75, `/signup`; in the app copy only), and
"model use is optional and off by default" (that line left the page on 2026-12-15 at the owner's request: it led with
plain keyword search and gave no reason to adopt; vector search is still mentioned only with its qualifier, in the
hybrid search card). It leads with merchandising and analytics and calls the engine "our core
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

## Added since: built features only

The one-command self-run package (PR #87, `docs/SELF_RUN.md`), sign-up through Keycloak (PR #84), limited public keys
for browsers (PR #88, replacing the old "keep keys off the browser" line), plans and the usage endpoint (PR #85,
no billing), and Postgres for several hosts with the SQLite copy command (PRs #93, #96).

**2026-12-24:** the admin console with a screenshot (PRs #118 to #120), a quickstart whose commands run as printed
(PRs #87, #130), and a design partner section. The owner approved its contact address (`discovery@koraiq.dev`) and its
offer: help loading a catalogue and setting up search, and feedback that shapes what is built. It promises no price,
service level or time.

The screenshot is the console's rule preview for "oak table" over the synthetic sample catalogue
(`scripts/self_run.sh seed`), with a rule that pins `HG-0049`, boosts the brand Brisselby and hides `HG-0035`. The analytics screen
is not shown, because its latency and rates would read as performance claims.

## Content-Security-Policy

`_headers` carries the same policy as the web app's nginx (`apps/discovery-web/nginx.conf.template`) minus the API and
sign-in origins this page never calls. The page uses no inline script or style, so it needs no exception.
