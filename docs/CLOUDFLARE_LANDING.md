# Cloudflare Pages: the landing page

The landing page is a static site in [`apps/landing/`](../apps/landing/), published to `discovery.koraiq.dev`
(positioning decision 13) by a GitHub workflow. **It is prepared, not deployed: the workflow deploys only after the
owner adds the two secrets below.** Until then it skips with a notice and CI stays green.

The site is only `index.html`, `styles.css`, `404.html`, `robots.txt` and `_headers`. The sign-up page (`/signup`), the
demo and the API are **not** part of this static site; nothing is hosted. Its calls to action point to the self-run
guide ([SELF_RUN.md](SELF_RUN.md)) and the docs on GitHub. The in-app `/welcome/` copy is generated from this site;
see [`apps/landing/README.md`](../apps/landing/README.md).

## What the workflow does

[`.github/workflows/landing-deploy.yml`](../.github/workflows/landing-deploy.yml) runs on a push to `main` that changes
`apps/landing/**` (and on a manual run), with read-only repository permissions and one deploy at a time. It:

1. Skips with a notice if `CLOUDFLARE_API_TOKEN` or `CLOUDFLARE_ACCOUNT_ID` is missing.
2. Creates the Pages project `discovery-landing` (production branch `main`) if it does not exist.
3. Deploys `apps/landing` with `cloudflare/wrangler-action`, pinned by commit SHA. No build step.
4. Attaches `discovery.koraiq.dev` to the project through the API, unless it is already attached. If the `koraiq.dev`
   zone is on this Cloudflare account, Pages creates the DNS record. If the API refuses, the run warns with what is
   needed and carries on.
5. Checks the deployment with `curl -sI` and fails unless the `Content-Security-Policy`, `X-Content-Type-Options`,
   `Strict-Transport-Security` and `Referrer-Policy` headers (from `_headers`) are present.

Every step is safe to repeat.

## The one step only the owner can do

1. In Cloudflare, create an **API token** (My Profile → API Tokens → Create Token → Custom token) with exactly:
   - **Account → Cloudflare Pages → Edit**
   - **Zone → DNS → Edit**, and **Zone → Zone → Read**, limited to the zone `koraiq.dev`

   Copy the token, and the **Account ID** (shown on the account's Workers & Pages overview).
2. In GitHub, repository **Settings → Secrets and variables → Actions → New repository secret**, add:
   - `CLOUDFLARE_API_TOKEN`: the token
   - `CLOUDFLARE_ACCOUNT_ID`: the account ID
3. Run the workflow once (**Actions → Landing deploy → Run workflow**) or push a change to `apps/landing/`.

Nothing else is manual. `koraiq.dev` must use Cloudflare DNS for the domain to attach by itself.

## Indexing (on since 2026-12-15)

The owner approved indexing on 2026-12-15. `apps/landing/index.html` has no robots meta and links its canonical URL.
`apps/landing/robots.txt` allows all crawlers, with explicit groups for the main search and AI crawlers, and names
`apps/landing/sitemap.xml`. `apps/landing/llms.txt` gives crawlers a summary and the doc links. `404.html` stays
`noindex`. The in-app `/welcome/` copy stays `noindex` too: `scripts/sync_landing.sh` turns the canonical link into a
robots meta there, so self-run installs do not compete with the public page.

To turn indexing off again, put `<meta name="robots" content="noindex, nofollow">` back in `index.html`, set
`robots.txt` to `User-agent: *` and `Disallow: /`, run `scripts/sync_landing.sh` and merge to `main`.

Before changing the copy, re-read what the page may say in [`apps/landing/README.md`](../apps/landing/README.md).
