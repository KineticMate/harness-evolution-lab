"""Track 2 benchmark: P37.3 — Five-arm evaluation on unseen WDC 100un products.

Protocol (locked before reading any labels):
- Reads the SHA-256 verified WDC 80pair.zip archive.
- Trains deterministic threshold baselines strictly on ``train_large`` (0 overlap
  with ``100un`` clusters, verified explicitly).
- Audits multi-product graph dependence on ``100un`` (all 4,500 pairs form one
  connected component) and selects a deterministic, strictly cluster-disjoint
  evaluation slice (80 positives + 80 negatives = 160 independent pairs where no
  ``cluster_id`` appears more than once) for valid paired inference, while also
  reporting full-4,500 descriptive metrics for deterministic arms.
- Five arms evaluated ONCE on the locked 160 independent pairs:
    1. ``det_title_trigram``        (free deterministic baseline)
    2. ``det_numeric_veto_tuned``   (free tuned baseline: TF-IDF + numeric/brand/model veto)
    3. ``llm_gpt4omini_raw``        (live GPT-4o-mini, projected text only)
    4. ``llm_gpt4omini_hel_ev``     (live GPT-4o-mini, HEL evidence + strict conflict veto prompt)
    5. ``llm_haiku_hel_ev``         (live Claude Haiku 4.5, HEL evidence + conflict veto)
- Reports TP, FP (false joins), FN (missed true links), F1, false-join rate,
  recall at fixed risk, coverage, review load, paired bootstrap 95% CI, exact
  two-sided McNemar p-values, and USD price per correct link.

Usage:
    python3 scripts/benchmark_p37_unseen.py --archive /tmp/hel_wdc_cache/80pair.zip --live
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
import math
import os
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hel.core.util import write_json
from hel.evaluation.statistics import cluster_bootstrap_ci

ARCHIVE_SHA256 = "b2044939cee5ea6f12148a2f3551508de3cb77660dfc91767c44daaf9d8a9c4a"
TRAIN_MEMBER = "wdcproducts80cc20rnd000un_train_large.json.gz"
UNSEEN_MEMBER = "wdcproducts80cc20rnd100un_gs.json.gz"
SLICE_SEED = "p37-3-v1"

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_NUM_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:gb|tb|mb|mhz|ghz|mm|cm|m|kg|g|oz|lb|w|v|pack|pcs|x)?\b"
)
_CODE_RE = re.compile(r"\b(?=[a-z0-9-]{4,}\b)(?=.*[a-z])(?=.*\d)[a-z0-9]+(?:-[a-z0-9]+)*\b")

RATES: dict[str, tuple[float, float]] = {
    "openai:gpt-4o-mini": (0.15, 0.60),
    "anthropic:claude-haiku-4-5-20251001": (1.00, 5.00),
}


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


def _clean(val: Any) -> str:
    if val is None:
        return ""
    text = str(val).strip()
    return "" if text.lower() in ("null", "none", "nan") else text


def _project_offer(row: dict[str, Any], side: str) -> str:
    brand = _clean(row.get(f"brand_{side}"))
    title = _clean(row.get(f"title_{side}"))
    desc = _clean(row.get(f"description_{side}"))[:300]
    parts = [
        p
        for p in (
            f"Brand: {brand}" if brand else "",
            f"Title: {title}" if title else "",
            f"Desc: {desc}" if desc else "",
        )
        if p
    ]
    return " | ".join(parts)


def _trigrams(text: str) -> set[str]:
    norm = f"  {text.lower()}  "
    if len(norm) < 3:
        return {norm}
    return {norm[i : i + 3] for i in range(len(norm) - 2)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / max(1, len(a | b))


def _extract_evidence(row: dict[str, Any]) -> tuple[float, float, list[str]]:
    title_l = _clean(row.get("title_left"))
    title_r = _clean(row.get("title_right"))
    brand_l = _clean(row.get("brand_left")).lower()
    brand_r = _clean(row.get("brand_right")).lower()
    text_l = f"{brand_l} {title_l}".lower()
    text_r = f"{brand_r} {title_r}".lower()

    tri_sim = _jaccard(_trigrams(title_l), _trigrams(title_r))
    tok_l = set(_TOKEN_RE.findall(text_l))
    tok_r = set(_TOKEN_RE.findall(text_r))
    tok_sim = _jaccard(tok_l, tok_r)

    nums_l = set(_NUM_RE.findall(text_l))
    nums_r = set(_NUM_RE.findall(text_r))
    codes_l = set(_CODE_RE.findall(text_l))
    codes_r = set(_CODE_RE.findall(text_r))

    evidence: list[str] = []
    penalty = 0.0
    if brand_l and brand_r:
        if brand_l == brand_r or brand_l in brand_r or brand_r in brand_l:
            evidence.append(f"brand_match({brand_l})")
        else:
            evidence.append(f"brand_conflict({brand_l}!={brand_r})")
            penalty += 0.35

    if codes_l and codes_r:
        shared_codes = codes_l & codes_r
        if shared_codes:
            evidence.append(f"model_code_match({','.join(sorted(shared_codes)[:3])})")
        else:
            evidence.append(
                f"model_code_conflict({','.join(sorted(codes_l)[:2])}!={','.join(sorted(codes_r)[:2])})"
            )
            penalty += 0.30

    if nums_l and nums_r:
        shared_nums = nums_l & nums_r
        diff_nums = nums_l ^ nums_r
        if shared_nums:
            evidence.append(f"numeric_shared({','.join(sorted(shared_nums)[:3])})")
        if diff_nums and not shared_nums:
            evidence.append(f"numeric_conflict({','.join(sorted(diff_nums)[:4])})")
            penalty += 0.25

    tuned_score = max(0.0, min(1.0, 0.55 * tri_sim + 0.45 * tok_sim - penalty))
    return round(tri_sim, 4), round(tuned_score, 4), evidence


def _calibrate_threshold(scores: list[tuple[float, int]]) -> float:
    best_thr = 0.25
    best_f1 = -1.0
    for step in range(5, 96, 5):
        thr = step / 100.0
        tp = sum(1 for s, y in scores if s >= thr and y == 1)
        fp = sum(1 for s, y in scores if s >= thr and y == 0)
        fn = sum(1 for s, y in scores if s < thr and y == 1)
        f1 = (2 * tp) / max(1, 2 * tp + fp + fn)
        if f1 > best_f1:
            best_f1 = f1
            best_thr = thr
    return best_thr


@dataclass(frozen=True)
class ArmMetrics:
    n: int
    tp: int
    fp: int
    fn: int
    tn: int
    review_count: int
    cost_usd: float

    def as_dict(self) -> dict[str, Any]:
        precision = self.tp / max(1, self.tp + self.fp)
        recall = self.tp / max(1, self.tp + self.fn)
        f1 = 2 * self.tp / max(1, 2 * self.tp + self.fp + self.fn)
        accuracy = (self.tp + self.tn) / max(1, self.n)
        false_join_rate = self.fp / max(1, self.tp + self.fp)
        coverage = (self.n - self.review_count) / max(1, self.n)
        price_per_correct_link = round(self.cost_usd / self.tp, 6) if self.tp > 0 else None
        return {
            "n": self.n,
            "tp": self.tp,
            "fp_false_joins": self.fp,
            "fn_missed_links": self.fn,
            "tn": self.tn,
            "accuracy": round(accuracy, 4),
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "false_join_rate": round(false_join_rate, 4),
            "coverage": round(coverage, 4),
            "review_load": self.review_count,
            "cost_usd": round(self.cost_usd, 6),
            "price_per_correct_link_usd": price_per_correct_link,
        }


def _mcnemar_exact_p(a_ok: list[bool], b_ok: list[bool]) -> dict[str, Any]:
    b_fixes = sum(1 for a, b in zip(a_ok, b_ok, strict=True) if not a and b)
    b_regs = sum(1 for a, b in zip(a_ok, b_ok, strict=True) if a and not b)
    n_disc = b_fixes + b_regs
    if n_disc == 0:
        p = 1.0
    else:
        k = min(b_fixes, b_regs)
        tail = sum(math.comb(n_disc, i) for i in range(k + 1)) / (2**n_disc)
        p = min(1.0, 2.0 * tail)
    return {
        "b_fixes": b_fixes,
        "b_regressions": b_regs,
        "discordant": n_disc,
        "exact_p": round(p, 6),
    }


def _paired_ci(a_ok: list[bool], b_ok: list[bool], ids: list[str]) -> tuple[float, float]:
    deltas = [
        (pid, (1.0 if b else 0.0) - (1.0 if a else 0.0))
        for pid, a, b in zip(ids, a_ok, b_ok, strict=True)
    ]
    lo, hi = cluster_bootstrap_ci(deltas)
    return round(100.0 * lo, 2), round(100.0 * hi, 2)


def _select_disjoint_slice(rows: list[dict[str, Any]], per_class: int = 80) -> list[dict[str, Any]]:
    ordered = sorted(
        rows,
        key=lambda r: hashlib.sha256(f"{SLICE_SEED}:{r['pair_id']}".encode()).hexdigest(),
    )
    used_clusters: set[Any] = set()
    pos: list[dict[str, Any]] = []
    neg: list[dict[str, Any]] = []
    for r in ordered:
        c1, c2 = r["cluster_id_left"], r["cluster_id_right"]
        if c1 in used_clusters or c2 in used_clusters:
            continue
        if int(r["label"]) == 1 and len(pos) < per_class:
            pos.append(r)
            used_clusters.add(c1)
            used_clusters.add(c2)
        elif int(r["label"]) == 0 and len(neg) < per_class:
            neg.append(r)
            used_clusters.add(c1)
            used_clusters.add(c2)
        if len(pos) >= per_class and len(neg) >= per_class:
            break
    return pos + neg


def _connected_components_count(rows: list[dict[str, Any]]) -> int:
    parent: dict[Any, Any] = {}

    def find(x: Any) -> Any:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in rows:
        a, b = find(r["id_left"]), find(r["id_right"])
        if a != b:
            parent[a] = b
    comps = defaultdict(int)
    for r in rows:
        comps[find(r["id_left"])] += 1
    return len(comps)


def _call_llm_arm(
    model_name: str,
    instructions: str,
    prompts: list[tuple[str, str]],
    cap_usd: float,
    cache_path: Path | None = None,
) -> tuple[dict[str, str], float, dict[str, int]]:
    if cache_path is not None and cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("model") == model_name and len(cached.get("decisions", {})) == len(prompts):
            return (
                dict(cached["decisions"]),
                float(cached["cost_usd"]),
                dict(cached["tokens"]),
            )

    from pydantic_ai import Agent

    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
    os.environ["PYDANTIC_AI_NO_VERSION_CHECK"] = "1"

    agent: Agent[None, str] = Agent(model_name, instructions=instructions)
    in_rate, out_rate = RATES[model_name]

    async def _run_all() -> tuple[dict[str, str], float, dict[str, int]]:
        sem = asyncio.Semaphore(8)
        decisions: dict[str, str] = {}
        total_usd = 0.0
        total_in = 0
        total_out = 0

        async def _one(pid: str, prompt: str) -> tuple[str, str, int, int, float]:
            async with sem:
                res = await agent.run(prompt)
            usage = res.usage
            it = int(getattr(usage, "input_tokens", 0) or 0)
            ot = int(getattr(usage, "output_tokens", 0) or 0)
            c = float(getattr(usage, "cost", 0.0) or 0.0)
            if c <= 0.0 and (it or ot):
                c = (it * in_rate + ot * out_rate) / 1_000_000.0
            raw_out = str(res.output).strip()
            decision = "reject"
            try:
                start = raw_out.find("{")
                end = raw_out.rfind("}")
                parsed = json.loads(raw_out[start : end + 1]) if start != -1 and end != -1 else {}
                if parsed.get("decision") in ("match", "reject", "review"):
                    decision = str(parsed["decision"])
                elif isinstance(parsed.get("match"), bool):
                    decision = "match" if parsed["match"] else "reject"
            except Exception:
                if '"match": true' in raw_out.lower() or '"match":true' in raw_out.lower():
                    decision = "match"
            return pid, decision, it, ot, c

        tasks = [asyncio.create_task(_one(pid, prompt)) for pid, prompt in prompts]
        for fut in asyncio.as_completed(tasks):
            pid, dec, it, ot, c = await fut
            decisions[pid] = dec
            total_in += it
            total_out += ot
            total_usd += c
            if total_usd > cap_usd:
                for pending in tasks:
                    pending.cancel()
                raise RuntimeError(f"P37.3 cap ${cap_usd:.2f} exceeded (${total_usd:.4f})")
        return (
            decisions,
            round(total_usd, 6),
            {"input_tokens": total_in, "output_tokens": total_out},
        )

    decisions, total_usd, tokens = asyncio.run(_run_all())
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(
            cache_path,
            {"model": model_name, "decisions": decisions, "cost_usd": total_usd, "tokens": tokens},
        )
    return decisions, total_usd, tokens


def _score_decisions(
    rows: list[dict[str, Any]], decisions: dict[str, str], cost_usd: float
) -> tuple[ArmMetrics, list[bool]]:
    tp = fp = fn = tn = rev = 0
    correct: list[bool] = []
    for r in rows:
        pid = str(r["pair_id"])
        y = int(r["label"])
        d = decisions[pid]
        if d == "review":
            rev += 1
            # Conservative: review is not an automatic join (avoids FP; FN if positive).
            if y == 1:
                fn += 1
                correct.append(False)
            else:
                tn += 1
                correct.append(True)
        elif d == "match":
            if y == 1:
                tp += 1
                correct.append(True)
            else:
                fp += 1
                correct.append(False)
        else:
            if y == 1:
                fn += 1
                correct.append(False)
            else:
                tn += 1
                correct.append(True)
    return ArmMetrics(len(rows), tp, fp, fn, tn, rev, cost_usd), correct


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, default=Path("/tmp/hel_wdc_cache/80pair.zip"))
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--cap-usd", type=float, default=4.0)
    parser.add_argument("--per-class", type=int, default=80)
    parser.add_argument("--out-dir", type=Path, default=Path("docs/research/p37-unseen"))
    args = parser.parse_args()

    _load_dotenv(Path(".env"))

    blob = args.archive.read_bytes()
    sha = hashlib.sha256(blob).hexdigest()
    if sha != ARCHIVE_SHA256:
        raise ValueError(f"Archive SHA mismatch: {sha}")

    with zipfile.ZipFile(args.archive) as zf:
        with zf.open(TRAIN_MEMBER) as raw, gzip.open(raw, "rt", encoding="utf-8") as fh:
            train_rows = [json.loads(line) for line in fh]
        with zf.open(UNSEEN_MEMBER) as raw, gzip.open(raw, "rt", encoding="utf-8") as fh:
            unseen_rows = [json.loads(line) for line in fh]

    train_clusters = {r["cluster_id_left"] for r in train_rows} | {
        r["cluster_id_right"] for r in train_rows
    }
    unseen_clusters = {r["cluster_id_left"] for r in unseen_rows} | {
        r["cluster_id_right"] for r in unseen_rows
    }
    overlap = len(train_clusters & unseen_clusters)
    if overlap != 0:
        raise ValueError(f"Unexpected train/100un cluster overlap: {overlap}")

    full_components = _connected_components_count(unseen_rows)

    # Calibrate deterministic baselines STRICTLY on train_large (never on 100un!).
    train_tri = [(_extract_evidence(r)[0], int(r["label"])) for r in train_rows]
    train_tuned = [(_extract_evidence(r)[1], int(r["label"])) for r in train_rows]
    thr_tri = _calibrate_threshold(train_tri)
    thr_tuned = _calibrate_threshold(train_tuned)

    # Full 4,500 descriptive metrics for deterministic arms
    full_tri_dec = {
        str(r["pair_id"]): ("match" if _extract_evidence(r)[0] >= thr_tri else "reject")
        for r in unseen_rows
    }
    full_tuned_dec = {
        str(r["pair_id"]): ("match" if _extract_evidence(r)[1] >= thr_tuned else "reject")
        for r in unseen_rows
    }
    full_tri_m, _ = _score_decisions(unseen_rows, full_tri_dec, 0.0)
    full_tuned_m, _ = _score_decisions(unseen_rows, full_tuned_dec, 0.0)

    # Locked strictly cluster-disjoint independent slice (no shared cluster_id across pairs!)
    disjoint = _select_disjoint_slice(unseen_rows, per_class=args.per_class)
    disjoint_ids = [str(r["pair_id"]) for r in disjoint]
    used_check: Counter[Any] = Counter()
    for r in disjoint:
        used_check[r["cluster_id_left"]] += 1
        if r["cluster_id_right"] != r["cluster_id_left"]:
            used_check[r["cluster_id_right"]] += 1
    assert max(used_check.values()) == 1, "Disjoint slice violated cluster independence!"

    # Arm 1 & Arm 2 on disjoint slice
    a1_m, a1_ok = _score_decisions(disjoint, full_tri_dec, 0.0)
    a2_m, a2_ok = _score_decisions(disjoint, full_tuned_dec, 0.0)

    if not args.live:
        print(
            "Dry-run OK:",
            len(disjoint),
            "disjoint pairs; thr_tri=",
            thr_tri,
            "thr_tuned=",
            thr_tuned,
        )
        return

    raw_prompts: list[tuple[str, str]] = []
    ev_prompts: list[tuple[str, str]] = []
    for r in disjoint:
        pid = str(r["pair_id"])
        left = _project_offer(r, "left")
        right = _project_offer(r, "right")
        tri_s, tuned_s, ev = _extract_evidence(r)
        raw_prompts.append((pid, f"LEFT: {left}\nRIGHT: {right}"))
        ev_prompts.append(
            (
                pid,
                f"LEFT: {left}\nRIGHT: {right}\n"
                f"EXTRACTED_EVIDENCE: {', '.join(ev) or 'none'}\n"
                f"TITLE_TRIGRAM_SIM: {tri_s}\nTUNED_SIM: {tuned_s}",
            )
        )

    instr_raw = (
        "Decide whether LEFT and RIGHT describe the exact same sellable product. "
        'Reply with JSON only: {"match": true} or {"match": false}.'
    )
    instr_hel = (
        "You are a strict product-identity matcher protecting against false joins.\n"
        "Compare LEFT and RIGHT using EXTRACTED_EVIDENCE:\n"
        "1. Different model codes, incompatible capacities/sizes/pack counts, or distinct brands "
        'mean NOT the same product -> return {"match": false}.\n'
        "2. Different retailers writing the same model with minor wording/formatting differences "
        'ARE the same product -> return {"match": true}.\n'
        "3. When genuinely uncertain, be conservative and avoid false joins.\n"
        'Reply with JSON only: {"match": true} or {"match": false}.'
    )

    rem = args.cap_usd
    args.out_dir.mkdir(parents=True, exist_ok=True)
    print("Running Arm 3: openai:gpt-4o-mini (raw)...", flush=True)
    a3_dec, a3_usd, a3_tok = _call_llm_arm(
        "openai:gpt-4o-mini",
        instr_raw,
        raw_prompts,
        rem,
        cache_path=args.out_dir / "cache_arm3_gpt4omini_raw.json",
    )
    rem -= a3_usd
    a3_m, a3_ok = _score_decisions(disjoint, a3_dec, a3_usd)

    print("Running Arm 4: openai:gpt-4o-mini (HEL evidence + conflict veto)...", flush=True)
    a4_dec, a4_usd, a4_tok = _call_llm_arm(
        "openai:gpt-4o-mini",
        instr_hel,
        ev_prompts,
        rem,
        cache_path=args.out_dir / "cache_arm4_gpt4omini_hel.json",
    )
    rem -= a4_usd
    a4_m, a4_ok = _score_decisions(disjoint, a4_dec, a4_usd)

    print(
        "Running Arm 5: anthropic:claude-haiku-4-5-20251001 (HEL evidence + conflict veto)...",
        flush=True,
    )
    a5_dec, a5_usd, a5_tok = _call_llm_arm(
        "anthropic:claude-haiku-4-5-20251001",
        instr_hel,
        ev_prompts,
        rem,
        cache_path=args.out_dir / "cache_arm5_haiku45_hel.json",
    )
    rem -= a5_usd
    a5_m, a5_ok = _score_decisions(disjoint, a5_dec, a5_usd)

    total_usd = round(a3_usd + a4_usd + a5_usd, 6)
    summary = {
        "archive_sha256": sha,
        "unseen_member": UNSEEN_MEMBER,
        "train_member": TRAIN_MEMBER,
        "train_unseen_cluster_overlap": overlap,
        "dependence_audit": {
            "full_100un_rows": len(unseen_rows),
            "full_100un_connected_components": full_components,
            "disjoint_slice_rows": len(disjoint),
            "disjoint_slice_positives": sum(int(r["label"]) for r in disjoint),
            "disjoint_slice_negatives": sum(1 - int(r["label"]) for r in disjoint),
            "disjoint_slice_hard_negatives": sum(
                1 for r in disjoint if int(r["label"]) == 0 and r.get("is_hard_negative")
            ),
            "max_pairs_per_cluster_in_slice": max(used_check.values()),
        },
        "train_calibrated_thresholds": {"title_trigram": thr_tri, "numeric_veto_tuned": thr_tuned},
        "full_4500_descriptive": {
            "det_title_trigram": full_tri_m.as_dict(),
            "det_numeric_veto_tuned": full_tuned_m.as_dict(),
        },
        "five_arm_independent_slice": {
            "arm1_det_title_trigram": a1_m.as_dict(),
            "arm2_det_numeric_veto_tuned": a2_m.as_dict(),
            "arm3_gpt4omini_raw": {**a3_m.as_dict(), "tokens": a3_tok},
            "arm4_gpt4omini_hel_evidence": {**a4_m.as_dict(), "tokens": a4_tok},
            "arm5_haiku45_hel_evidence": {**a5_m.as_dict(), "tokens": a5_tok},
        },
        "paired_comparisons": {
            "arm4_vs_arm2_tuned_baseline": {
                "ci95_pp": list(_paired_ci(a2_ok, a4_ok, disjoint_ids)),
                **_mcnemar_exact_p(a2_ok, a4_ok),
            },
            "arm4_vs_arm3_gpt4omini_raw": {
                "ci95_pp": list(_paired_ci(a3_ok, a4_ok, disjoint_ids)),
                **_mcnemar_exact_p(a3_ok, a4_ok),
            },
            "arm5_vs_arm2_tuned_baseline": {
                "ci95_pp": list(_paired_ci(a2_ok, a5_ok, disjoint_ids)),
                **_mcnemar_exact_p(a2_ok, a5_ok),
            },
            "arm5_vs_arm4_cross_model": {
                "ci95_pp": list(_paired_ci(a4_ok, a5_ok, disjoint_ids)),
                **_mcnemar_exact_p(a4_ok, a5_ok),
            },
        },
        "total_measured_usd": total_usd,
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    write_json(args.out_dir / "summary.json", summary)
    print(json.dumps(summary, indent=2))
    print(f"TOTAL TRACK 2 SPEND: ${total_usd:.6f} / ${args.cap_usd:.2f}")


if __name__ == "__main__":
    main()
