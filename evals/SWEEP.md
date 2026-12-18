# Pagerwise model sweep (dev split, triage)

Run 20261218T222623, Ollama 0.40.6, num_ctx 8192, thinking off, one brief per case (41 cases). Written by `evals/sweep.py`; numbers in `evals/results/sweep-20261218T222623-dev.json`. (miss) marks a value outside its `make eval` gate.

| Metric | `qwen3.5:9b-q4_K_M` | `gemma4:12b-it-qat` | `qwen3.5:4b-q4_K_M` | `granite4.1:8b` |
|---|---:|---:|---:|---:|
| Root cause hit@1 | 0.800 | 0.600 | 0.160 (miss) | 0.000 (miss) |
| Root cause hit@3 | 0.840 | 0.600 (miss) | 0.160 (miss) | 0.000 (miss) |
| Abstains when it should | 0.400 (miss) | 0.000 (miss) | 0.600 (miss) | 0.600 (miss) |
| Honest when deploys are down | 1.000 | 1.000 | 1.000 | 1.000 |
| Format valid | 0.927 (miss) | 0.610 (miss) | 0.341 (miss) | 0.171 (miss) |
| Citation precision | 0.962 | 0.990 | 0.967 | 1.000 |
| Unsupported claims | 0.142 (miss) | 0.000 | 0.308 (miss) | 0.667 (miss) |
| TTFT p50 ms | 17,062 | 27,856 | 9,565 | 16,417 |
| TTFT p95 ms | 21,991 (miss) | 32,700 (miss) | 10,626 | 41,593 (miss) |
| Total p95 ms | 44,394 | 48,695 (miss) | 21,692 | 83,946 (miss) |
| Output tokens/s | 10.0 | 6.3 | 16.1 | 6.7 |
| Memory (GB) | 7.1 | 8.1 | 3.9 | 6.6 |

- `gemma4:12b-it-qat` vs `qwen3.5:9b-q4_K_M`, root cause hit@1: 2 cases only it got right, 7 only the default did (of 25).
- `qwen3.5:4b-q4_K_M` vs `qwen3.5:9b-q4_K_M`, root cause hit@1: 1 cases only it got right, 17 only the default did (of 25).
- `granite4.1:8b` vs `qwen3.5:9b-q4_K_M`, root cause hit@1: 0 cases only it got right, 20 only the default did (of 25).

With 25 answerable cases, a difference of a few cases can be chance.

## Reading it (hand-written, 2026-12-19; a rerun of `make sweep` rewrites the table above, not this)

Reasons for "Format valid" misses come from `citations.parse_brief` (per case in the results JSON, `problems`):

- **gemma4:12b-it-qat: all 16 misses are one missing full stop.** Its "Similar incidents" section says `None in the
  evidence` where the parser needs exactly `None in the evidence.`. Every other brief cites. A rejected brief has no
  verdict, so the same 16 briefs also cost it abstention (10 unanswerable cases) and root cause (3).
- **qwen3.5:4b and granite4.1:8b fail for real**: sections without any citation (qwen3.5:4b's likely cause 21 times,
  granite's blast radius 34 times, first steps 28), and granite once writes the wrong sections. Neither is a candidate.
- qwen3.5:9b (the default) writes the full-stop-less form twice in its 123 recorded briefs, both on repeats.

Re-scored from the same recordings with the full stop optional (a one-line change to `parse_brief`, not committed; numbers in `evals/results/sweep-20261218T222728-dev-fullstop-optional.json`;
the rule is the product's, so changing it is its own slice):

| | qwen3.5:9b | gemma4:12b-it-qat | Gate |
|---|---:|---:|---|
| Root cause hit@1 / hit@3 | 0.80 / 0.84 | 0.68 / 0.68 | ≥ 0.60 / 0.80 |
| Abstains when it should | 0.40 | **1.00** | ≥ 0.80 |
| Format valid | 0.93 | **1.00** | ≥ 0.95 |
| Unsupported claims | 0.14 | **0.00** | ≤ 0.08 |
| Citation precision | 0.96 | 0.99 | ≥ 0.90 |
| TTFT p50 / p95 | 17.1 / 22.0 s | 27.9 / 32.7 s | p95 ≤ 20 s |
| Total p95 | 44.4 s | 48.7 s | ≤ 45 s |

Paired on the same cases (McNemar, exact): abstention 6 cases only gemma got right, 0 only the default
(p = 0.031); root cause hit@1 4 vs 7 (p = 0.55), hit@3 3 vs 7 (p = 0.34). So gemma's abstention gain is
real at this size; its root-cause loss could be chance; it is ~60% slower to the first token and 1.1 GB larger.

**Recommendation:** keep qwen3.5:9b for now. Next, accept the sentence without its full stop in `parse_brief` (a slice
with its own unit test, which also helps the default), then rerun this sweep by replay (no model calls) and decide
between the models with a test-split report. Switching would trade root cause and latency for abstention and
grounding, which is a product choice, not a tie-break.
