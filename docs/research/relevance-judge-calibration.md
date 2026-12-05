# Relevance judge calibration on WANDS (2026-12-04)

How well an LLM judge agrees with human labels. Run with `app/evaluation/calibrate_relevance_judge.py` on WANDS (Wayfair, MIT, English home goods).

Setup: 300 query-product pairs, stratified 100 per human label (Exact, Partial, Irrelevant), seed 7. The judge never saw the human label. Every pair was answered; no unusable replies. This is one sample, so it shows direction only.

| | Claude Haiku (Claude CLI) | Local `qwen3:latest` (Ollama) |
|---|---|---|
| Accuracy (95% interval) | 76.7% (72.0 to 81.3) | 64.3% (58.7 to 70.0) |
| Cohen kappa | 0.65 | 0.47 |
| Quadratic-weighted kappa (95% interval) | 0.81 (0.76 to 0.85) | 0.63 (0.55 to 0.71) |
| Relevant vs irrelevant accuracy | 85.0% | 80.3% |
| Macro F1 | 0.77 | 0.64 |
| Run time | 756 s | 866 s |
| Cost | $0.09 at list price | none |

Per label (precision / recall):

| Label | Haiku | qwen3 |
|---|---|---|
| Exact | 0.90 / 0.83 | 0.65 / 0.85 |
| Partial | 0.63 / 0.76 | 0.52 / 0.57 |
| Irrelevant | 0.82 / 0.71 | 0.84 / 0.51 |

Confusion matrices (rows human, columns judge: Exact / Partial / Irrelevant):

| Human | Haiku | qwen3 |
|---|---|---|
| Exact | 83 / 17 / 0 | 85 / 15 / 0 |
| Partial | 8 / 76 / 16 | 33 / 57 / 10 |
| Irrelevant | 1 / 28 / 71 | 12 / 37 / 51 |

## Reading

- Haiku agrees with the human labels clearly better than qwen3; the accuracy intervals do not overlap.
- Both judges mostly err by one grade. Haiku almost never makes a two-grade error, which is why its weighted kappa is much higher than its plain kappa.
- qwen3 is lenient: only 51% of human-Irrelevant pairs come back Irrelevant, and a third of Partial pairs are raised to Exact.
- Partial is the noisiest grade for both. For coarse relevant-or-not checks both are usable (80 to 85%).
- Use Haiku to compare systems; treat qwen3 as a free smoke test. Neither replaces human labels when exact grades matter.

Raw results were written outside the repository. The Claude run needed `--confirm-live`.
