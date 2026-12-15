# Cloudflare Pages: the landing page

The landing page is a static site in [`apps/landing/`](../apps/landing/) that can be served by Cloudflare Pages at
`discovery.koraiq.dev` (positioning decision 13). **It is prepared, not deployed.** Nothing here has been run against
Cloudflare; every step below is yours to do.

The site is only `index.html`, `styles.css`, `404.html`, `robots.txt` and `_headers`. The sign-up page (`/signup`), the
demo and the API are **not** part of this static site; nothing is hosted. Its calls to action point to the self-run
guide ([SELF_RUN.md](SELF_RUN.md)) and the docs on GitHub.

The in-app copy at `/welcome/` is generated from this site by `scripts/sync_landing.sh`; see
[`apps/landing/README.md`](../apps/landing/README.md).

## 1. Create the Pages project

In the Cloudflare dashboard: **Workers & Pages → Create → Pages → Connect to Git**, and pick the
`gpatwa/agentic-search-discovery` repository.

| Setting | Value |
|---|---|
| Production branch | `main` |
| Framework preset | None |
| Build command | *(leave empty)* |
| Build output directory | `apps/landing` |
| Root directory | *(leave as the repository root)* |

Save and deploy. Cloudflare serves the files as they are; no build runs. Every push to `main` redeploys, and other
branches get preview URLs (both carry `noindex` while the launch switch is off).

## 2. Add the custom domain

In the project: **Custom domains → Set up a custom domain → `discovery.koraiq.dev`**. With `koraiq.dev` on Cloudflare
DNS, Cloudflare adds the CNAME record and issues the certificate for you. Wait until the domain shows **Active**.
`.dev` is on the browsers' HSTS preload list, so it is HTTPS-only from the start.

## 3. Check the headers after the deploy

```bash
curl -sI https://discovery.koraiq.dev/
```

Expect these in the response (`_headers` is applied by Cloudflare only, so a local server will not show them):

- `content-security-policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'`
- `x-content-type-options: nosniff`
- `referrer-policy: no-referrer`
- `strict-transport-security: max-age=31536000`

Also check `curl -s https://discovery.koraiq.dev/robots.txt` (`Disallow: /`) and that
`curl -sI https://discovery.koraiq.dev/no-such-page` answers 404 with the `404.html` page.

## 4. Turn on indexing at launch

While the site is not launched it carries two blockers. At launch, make exactly these two edits and merge to `main`:

1. In `apps/landing/index.html`, delete the line `<meta name="robots" content="noindex, nofollow">`.
2. In `apps/landing/robots.txt`, replace `Disallow: /` with an empty `Disallow:` (or delete the file).

Then run `scripts/sync_landing.sh` and commit the result: the in-app `/welcome/` copy follows the same edit (CI fails if
it does not). `404.html` stays `noindex`.

Before launching, re-read what the page may say in [`apps/landing/README.md`](../apps/landing/README.md).
