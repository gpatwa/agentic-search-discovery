# Plan: the hosted service (draft, 2026-12-16)

**Status.** Written as a hosted-only plan. On 2026-12-16 the owner decided to offer **both** a hosted service and
self-run, including on-premises (POSITIONING.md, decision 14). So this plan now covers the hosted side, and self-run
stays as it is. The section "What hosted-only changes" below records the original analysis; with both offered, decision
4's customer remains the self-run and on-premises customer. The other decisions it needs are open in
[POSITIONING.md](POSITIONING.md), section 7, decisions 15 to 19. Apart from section 3, item 1 (built and
tested locally), nothing here is built, deployed or published, and the Azure hold still applies.

## What hosted-only changes

Several current decisions assume that customers run the product themselves:
- decision 5, self-run first;
- decision 11, local only;
- decision 4, the first target customer: teams on OpenSearch, or teams that must keep data in their own environment;
- the landing copy: "run it yourself under Apache 2.0".

Those teams are the least likely to buy a hosted service. Hosted-only therefore means choosing a new first customer,
rewriting the landing page, and deciding the licence: under Apache 2.0, anyone may host the same code.

## 1. Architecture

| Layer | Hosted design |
|---|---|
| Control plane | Accounts, keys, rules, synonyms, rewrites, rebuild orchestration, usage and billing, admin console, MCP. One deployment at first. It holds account metadata and rules only, never catalogue or shopper data. |
| Data plane | Search and events APIs, deployed per region and scaled on their own. It works from a config snapshot, so search keeps running while the control plane is down. |
| Search engine | Managed OpenSearch per region. Small accounts share a cluster, with one index per account as today. Large accounts get a dedicated cluster as a paid tier. |
| Database | Managed Postgres per region; the Postgres store exists since PR #93. |
| Rate limits and caches | Managed Redis, already a backlog item. |
| Embeddings | The local Arctic Embed container, run as an internal service per region. Shopper queries never go to a third-party AI provider. |
| Rebuilds | A job queue with workers, separate from the API processes. |
| Event archive | Object storage per region, replacing the local JSONL files. |
| Hostnames | Console and control plane on `discovery.koraiq.dev`. Data plane per region, for example `eu.api.discovery.koraiq.dev` and `us.api.discovery.koraiq.dev`. |

**Residency.** Each account is pinned to a region when it is created. Its catalogue, vectors, query logs and events
stay in that region. Start with one region, where the first design partners are, and add a second only when a
customer requires it. Elastic Cloud Serverless and Amazon OpenSearch Serverless use the same split: regional data
planes that keep running without the control plane, and separate control-plane endpoints.

## 2. Choice of cloud (owner decision)

- **Azure.** Terraform, the pilot and a GitHub OIDC deploy identity exist already. Azure has no managed OpenSearch, so
  it would need OpenSearch on VMs or Kubernetes, or a third-party managed OpenSearch provider on Azure.
- **AWS.** It has managed OpenSearch Service (including its agentic search), managed Postgres and Redis. There is no
  infrastructure code for it yet.

Working lean: Azure with a managed OpenSearch provider. It reuses what exists and avoids running OpenSearch, the
hardest part to operate. Re-check this once the first customers' locations are known.

## 3. Build first (all local, no cloud needed)

Every item must also work self-run and on-premises: hosted-only parts (region pinning, the payment provider, the
status page) stay off by default, and a single self-run container keeps working with no Redis, queue or payment
provider.

1. **Done (2026-12-17). Control and data plane roles:** `DISCOVERY_ROLE=all|control|data`, defaulting to `all`, with a
   versioned config snapshot on the data plane and background query-log and event writes. See
   [../PLANES.md](../PLANES.md).
2. **Redis** for rate limits and the config-version signal.
3. **Region pinning** on accounts, with region-aware hostnames.
4. **A rebuild job queue** with separate workers.
5. **Console sign-in through an identity provider**, with team members and roles (admin, merchandiser). A pasted
   secret key is acceptable self-run, not for a hosted console.
6. **Billing:** connect the existing usage counters and plans (PR #85) to a payment provider; invoices and upgrades.
7. **Privacy:**
   - scrub query text before it is logged;
   - a residency and privacy page;
   - a subprocessor list;
   - data export and deletion on request (account deletion exists since PR #69).
8. **Tenant isolation tests:** prove that one account can never read another's index, rules or analytics, including
   under load.

## 4. Operations taken on

- **Service levels:** search availability and response time. Search sits in the shop's checkout path.
- **Monitoring:** dashboards and alerts per region, on-call, an incident process and a public status page.
- **Backups:** OpenSearch snapshots and Postgres point-in-time recovery, with restores tested.
- **Security:**
  - secrets in a vault;
  - encryption at rest and in transit;
  - an audit log of admin actions;
  - a penetration test before paid launch;
  - a path to SOC 2.
- **Abuse and noisy neighbours:** per-plan quotas (PR #85) enforced at the data plane.

## 5. Phases

| Phase | What happens | Done when |
|---|---|---|
| 0. Decisions | Decisions 14 to 19 in POSITIONING.md | All recorded |
| 1. Platform readiness (local) | Section 3, items 1 to 8 | Two regions simulated locally; isolation tests pass; the data plane serves with the control plane stopped |
| 2. Staging in the cloud | Terraform for one region; deploys from CI | Smoke test, load test and a tested restore in staging |
| 3. Private beta | 3 to 5 design partners, free, one region | Real traffic; service levels met for 4 weeks; no isolation issues |
| 4. Paid launch | Prices published, billing live, status page, penetration test done | First paying customer |

## 6. Decisions for the owner

These are decisions 14 to 19 in POSITIONING.md, section 7:
1. hosted-only, or hosted plus self-run;
2. a new first target customer;
3. the licence;
4. the cloud and the first region;
5. prices;
6. lifting the Azure hold for phase 2.
