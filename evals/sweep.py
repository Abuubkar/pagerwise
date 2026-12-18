"""Model sweep: the triage eval on the dev split for each model, same prompts, cases, evidence and checks.

Each model's briefs come from evals/recordings/ when recorded and from Ollama when not (the eval's --fill mode), so
a rerun replays and a new model is asked once. One brief per case for every model: quality is scored on the first
repeat anyway, and three repeats would triple a ~25-minute run per model. Models run one at a time, each unloaded
before the next; memory is the resident size of Ollama's model runner on a fresh load at the eval's num_ctx
(`ollama ps` under-counts models that read images).

The default model is not changed here: the sweep reports, and choosing is a decision for a person (an ADR).

Writes evals/results/sweep-<run>-dev.json and evals/SWEEP.md. Leaves evals/REPORT.md and evals/baseline.json alone.

  uv run python evals/sweep.py [--models qwen3.5:9b-q4_K_M,gemma4:12b-it-qat]
"""

import argparse
import asyncio
import json
import subprocess
from datetime import UTC, datetime

import httpx

import triage_eval
from pagerwise_api import embedding
from pagerwise_api.settings import settings
from run import EVALS, GATES, check_corpus_imported, eval_database, load_cases

# The current default first: the others are compared with it case by case.
MODELS = ["qwen3.5:9b-q4_K_M", "gemma4:12b-it-qat", "qwen3.5:4b-q4_K_M", "granite4.1:8b"]
ROWS = [  # metric, label, format
    ("triage.root_cause_hit_at_1", "Root cause hit@1", "{:.3f}"),
    ("triage.root_cause_hit_at_3", "Root cause hit@3", "{:.3f}"),
    ("triage.abstention", "Abstains when it should", "{:.3f}"),
    ("triage.degraded_honesty", "Honest when deploys are down", "{:.3f}"),
    ("triage.format_validity", "Format valid", "{:.3f}"),
    ("triage.citation_precision", "Citation precision", "{:.3f}"),
    ("triage.unsupported_claim_rate", "Unsupported claims", "{:.3f}"),
    ("triage.ttft_p50_ms", "TTFT p50 ms", "{:,.0f}"),
    ("triage.ttft_p95_ms", "TTFT p95 ms", "{:,.0f}"),
    ("triage.total_p95_ms", "Total p95 ms", "{:,.0f}"),
    ("triage.output_tokens_per_s", "Output tokens/s", "{:.1f}"),
    ("memory_gb", "Memory (GB)", "{:.1f}"),
]


async def unload_all(client: httpx.AsyncClient) -> None:
    for m in (await client.get("/api/ps")).json()["models"]:
        await client.post("/api/generate", json={"model": m["name"], "keep_alive": 0})


async def runner_memory_gb(client: httpx.AsyncClient, model: str) -> float | None:
    """Resident size of Ollama's runner with `model` freshly loaded at the eval's num_ctx, then unloaded."""
    await unload_all(client)
    await client.post("/api/chat", timeout=300, json={
        "model": model, "messages": [{"role": "user", "content": "hi"}], "stream": False, "think": False,
        "options": {"num_ctx": settings.llm_num_ctx, "num_predict": 1}})
    ps = (await asyncio.to_thread(subprocess.run, ["ps", "-axo", "rss=,command="], capture_output=True, text=True,
                                  check=True)).stdout
    await unload_all(client)
    sizes = [int(line.split(None, 1)[0]) for line in ps.splitlines() if "llama-server" in line or "ollama runner" in line]
    return round(max(sizes) * 1024 / 1e9, 1) if sizes else None


def gate_mark(metric: str, value: float) -> str:
    if metric not in GATES:
        return ""
    op, threshold = GATES[metric]
    return "" if (value >= threshold if op == ">=" else value <= threshold) else " (miss)"


def paired(per_model: dict[str, list[dict]]) -> list[str]:
    """Each model against the first on the same answerable cases: which root causes only one of them got."""
    base, *others = per_model
    right = {m: {r["case"] for r in rows if r.get("hit_at_1")} for m, rows in per_model.items()}
    total = sum(1 for r in per_model[base] if r["kind"] == "answerable")
    return [f"- `{m}` vs `{base}`, root cause hit@1: {len(right[m] - right[base])} cases only it got right, "
            f"{len(right[base] - right[m])} only the default did (of {total})." for m in others]


def report(result: dict) -> str:
    models = list(result["models"])
    intro = (f"Run {result['run']}, Ollama {result['ollama']}, num_ctx {settings.llm_num_ctx}, thinking off, one brief "
             f"per case ({result['cases']} cases). Written by `evals/sweep.py`; numbers in "
             f"`evals/results/sweep-{result['run']}-dev.json`. (miss) marks a value outside its `make eval` gate.")
    lines = ["# Pagerwise model sweep (dev split, triage)", "", intro, "",
             "| Metric | " + " | ".join(f"`{m}`" for m in models) + " |", "|---|" + "---:|" * len(models)]
    for metric, label, fmt in ROWS:
        cells = []
        for m in models:
            value = result["models"][m]["metrics"].get(metric)
            cells.append("n/a" if value is None else fmt.format(value) + gate_mark(metric, value))
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines += ["", *paired({m: r["per_case"] for m, r in result["models"].items()}), "",
              "With 25 answerable cases, a difference of a few cases can be chance.", ""]
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", default=",".join(MODELS))
    args = parser.parse_args()
    await check_corpus_imported()
    cases = [c for kind in ("answerable", "unanswerable", "degraded") for c in load_cases(kind, "dev")]
    url = await eval_database()
    await triage_eval.prepare_corpus(url)
    # Load the embedding models before the first brief: the runbook and postmortem searches have 2 s each, and a
    # cold model (first load, or a download) would time them out and change the prompt (docs/challenges.md).
    await asyncio.to_thread(embedding.embed_query_v2, "warm-up")
    await asyncio.to_thread(embedding.embed_passages, ["warm-up"])
    default = settings.llm_model
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    result: dict = {"run": run, "cases": len(cases), "models": {}}
    async with httpx.AsyncClient(base_url=settings.ollama_host, timeout=60) as client:
        result["ollama"] = (await client.get("/api/version")).json()["version"]
        for model in args.models.split(","):
            print(f"== {model}", flush=True)
            await unload_all(client)
            settings.llm_model = model
            try:
                records = await triage_eval.generate_briefs(url, cases, 1, live=False, fill=True)
            finally:
                settings.llm_model = default
            metrics, per_case = triage_eval.score_briefs(cases, records)
            for row, record in zip(per_case, (r for r in records if r["repeat"] == 0), strict=True):
                row["problems"] = record["problems"]  # why a brief was format_invalid, from citations.parse_brief
            citation_metrics, _ = triage_eval.check_citations(records)
            metrics |= citation_metrics | {"memory_gb": await runner_memory_gb(client, model)}
            result["models"][model] = {"metrics": metrics, "per_case": per_case}
            print("   " + ", ".join(f"{k.removeprefix('triage.')} {v:.3f}" for k, v in metrics.items()
                                    if isinstance(v, float)), flush=True)
        await unload_all(client)
    (EVALS / "results" / f"sweep-{run}-dev.json").write_text(json.dumps(result, indent=1, default=str) + "\n")
    (EVALS / "SWEEP.md").write_text(report(result))
    print("wrote evals/SWEEP.md")


if __name__ == "__main__":
    asyncio.run(main())
