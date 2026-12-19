"""Learn and verify Product Search repairs using exposed DEV tasks only."""

import argparse
import os
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import yaml

from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.policies import CONSTRAINTS, REWRITE, SpanRule
from hel.adapters.search.text import tokenize
from hel.core.harness import load_harness
from hel.core.types import Task
from hel.core.util import read_json, sha256_file, short_id, write_json
from hel.evolution.capability_gap import _observed_pool, diagnose
from hel.evolution.group_retrieval import group_proposals, prune_regressions
from hel.evolution.induction import propose_rules
from hel.evolution.repair_verifier import coverage_delta, verify_repair
from hel.evolution.retrieval_induction import propose_retrieval
from scripts.audit_p14b import require
from scripts.p14b_actions import actions, vocabulary
from scripts.p14b_lab import REPO
from scripts.repair_discover import changed, evaluate_dev, review, training
from scripts.run_p14b import HARNESS, digest

PAST = REPO / "docs/research/product-repair"


def transfer_dev():
    dev = training()
    require(
        sha256_file(PAST / "queries.json") == read_json(PAST / "protocol.json")["challenge"],
        "past query drift",
    )
    tasks = dev.tasks + [Task.model_validate(t) for t in read_json(PAST / "queries.json")]
    require(
        len({t.id for t in tasks}) == len(tasks) == 237
        and all(t.split == "dev" and not t.checks and not t.world for t in tasks),
        "unexpected DEV",
    )
    return replace(dev, tasks=tasks, checksum=digest([t.model_dump() for t in tasks]))


def filter_proposals(parent, baseline, diagnosis, catalog):
    words = {w for p in catalog for w in tokenize(p["title"])}
    markers, candidates = propose_rules(parent, baseline, diagnosis, words)
    if not candidates:
        return {}, []
    offers = []
    previous = yaml.safe_load((PAST / "proof/accepted.yaml").read_text())["span_rule"]["markers"]
    for cues in (list(markers), [m for m in previous if m in markers]):
        if not cues:
            continue
        for width in (1, 2, 4, 8):
            for guard in ("best", "ties"):
                rule = SpanRule(
                    markers=cues,
                    phase="results",
                    width=width,
                    protect_shared=True,
                    protect_intent=guard,
                )
                value = {**parent.yaml(CONSTRAINTS), "span_rule": rule.model_dump()}
                edit = yaml.safe_dump(value, sort_keys=False, default_flow_style=None, width=100)
                if any(o.edits[CONSTRAINTS] == edit for o in offers):
                    continue
                offers.append(
                    candidates[0].model_copy(
                        update=dict(
                            proposal_id=short_id("protected", parent.sha, edit),
                            mechanism="protect-intent",
                            edits={CONSTRAINTS: edit},
                            hypothesis="Protect the strongest positive match during filtering",
                        )
                    )
                )
    return markers, offers


DISCOVERY_CAP = 26000


def compare(before, after, targets):
    record = review(before, after)
    solved = [
        r.task
        for a, r in zip(before, after, strict=True)
        if r.task.id in targets and r.score.success and not a.score.success
    ]
    deltas = [
        coverage_delta(a.task, a.run.output.results, b.run.output.results)
        for a, b in zip(before, after, strict=True)
    ]
    record.update(
        target_wins=len(solved),
        target_families=len({t.family_id for t in solved}),
        lost_groups=sum(len(d["lost_groups"]) for d in deltas),
        lost_relevant=sum(len(d["lost_relevant"]) for d in deltas),
        new_empty=sum(d["new_empty"] for d in deltas),
    )
    record["safe"] = not any(
        record[k]
        for k in ("losses", "new_forbidden", "extra_tool_calls", "lost_groups", "new_empty")
    )
    return record


def pool_delta(tasks, before, after):
    gained = []
    lost = []
    for t in tasks:
        old, new = (_observed_pool(s[t.id]) for s in (before, after))
        for i, group in enumerate(t.relevant_groups):
            present = bool(old.intersection(group))
            covered = bool(new.intersection(group))
            if present != covered:
                (gained if covered else lost).append([t.id, i])
    return {"gained": gained, "lost": lost}


def discover(out):
    dev = transfer_dev()
    out.mkdir(exist_ok=False, parents=True)
    parent = load_harness(REPO / "harnesses/search-agent")
    catalog = read_json(dev.fixture_dir / "catalog.json")
    calls = Counter()
    phase = "diagnose"
    run = SearchAdapter.run

    def meter(self, *args, **kwargs):
        if sum(calls.values()) >= DISCOVERY_CAP:
            raise RuntimeError("Discovery budget exceeded")
        calls[phase] += 1
        return run(self, *args, **kwargs)

    def done(status):
        receipt = dict(
            dev=dev.checksum,
            n=len(dev.tasks),
            parent=parent.sha,
            calls=dict(calls),
            status=status,
            usd=0,
        )
        write_json(out / "discovery.json", receipt)
        print(receipt, flush=True)
        return receipt

    def verify(base, h, name, key):
        verdict = verify_repair(base, h, dev.tasks, dev.fixture_dir, out / name, edit_path=key)
        require(
            verdict["calls"] == calls[phase]
            and verdict["accepted"]
            and verdict["rollback"]["outputs_match"],
            "verification failed",
        )
        print(
            name,
            verdict["paired"]["parent_successes"],
            "->",
            verdict["paired"]["candidate_successes"],
            flush=True,
        )

    with (
        patch.dict(os.environ, HEL_ARTIFACTS=str(out.resolve() / "store")),
        patch.object(SearchAdapter, "run", meter),
    ):
        phase = "stock"
        historical = load_harness(REPO / HARNESS)
        _, _, stock_pack = evaluate_dev(historical, dev)
        stock = actions(parent, vocabulary(stock_pack), set())["mined-expansions"]
        (out / "stock.yaml").write_text(stock.edits[REWRITE])
        phase = "diagnose"
        baseline, spans, pack = evaluate_dev(parent, dev)
        legacy = actions(parent, vocabulary(pack), set())
        measured = {name: evaluate_dev(changed(parent, p), dev)[0] for name, p in legacy.items()}
        diag = diagnose(baseline, spans, measured)
        write_json(out / "diagnosis.json", diag)
        markers, proposals = filter_proposals(parent, baseline, diag, catalog)
        trials = []
        eligible = []
        phase = "filter"
        for p in proposals:
            h = changed(parent, p)
            rows, trace, _ = evaluate_dev(h, dev)
            metrics = compare(baseline, rows, set(diag["repair_ids"]))
            rule = h.yaml(CONSTRAINTS)["span_rule"]
            trials.append(dict(sha=h.sha, rule=rule, **metrics))
            if metrics["safe"] and metrics["target_families"] >= 2:
                key = (
                    -metrics["target_wins"],
                    -metrics["success"],
                    metrics["lost_relevant"],
                    metrics["forbidden"],
                    rule["width"],
                    len(rule["markers"]),
                )
                eligible.append((key, h, rows, trace))
        write_json(out / "filters.json", dict(markers=markers, trials=trials))
        if not eligible:
            return done("ABSTAIN_FILTER")
        _, protected, protected_rows, protected_trace = min(eligible, key=lambda v: v[0])
        phase = "verify_filter"
        verify(parent, protected, "filter-check", CONSTRAINTS)
        (out / "filter.yaml").write_text(protected.read(CONSTRAINTS))
        phase = "retrieval"
        diagnosis, proposals = propose_retrieval(
            protected, protected_rows, protected_trace, catalog
        )
        persistent = {
            i
            for group in diag["groups"]
            if group["stage"] == "retrieval"
            for i in group["task_ids"]
        }
        terms, extra = group_proposals(
            protected,
            protected_rows,
            protected_trace,
            catalog,
            persistent,
            yaml.safe_load(stock.edits[REWRITE])["expansions"],
        )
        diagnosis.update(persistent=sorted(persistent), group_terms=terms)
        proposals.extend(extra)
        targets = set(diagnosis["target_ids"]) | persistent
        trials = []
        eligible = []
        # Only the original group hypotheses get one bounded counterexample repair.
        queue = list(proposals)
        while queue:
            p = queue.pop(0)
            h = changed(protected, p)
            after, trace, _ = evaluate_dev(h, dev)
            stats = compare(protected_rows, after, targets)
            stats["persistent_wins"] = sum(
                r.task.id in persistent and r.score.success for r in after
            )
            pool = pool_delta(dev.tasks, protected_trace, trace)
            # Check the same rewrite in isolation before admitting the combination.
            standalone = changed(
                parent,
                p.model_copy(
                    update={
                        "base_harness_sha": parent.sha,
                        "proposal_id": short_id("alone", p.proposal_id),
                    }
                ),
            )
            alone_rows, _, _ = evaluate_dev(standalone, dev)
            alone = compare(baseline, alone_rows, targets)
            trials.append(
                dict(
                    sha=h.sha,
                    mechanism=p.mechanism,
                    proposal_id=p.proposal_id,
                    standalone_sha=standalone.sha,
                    paired=stats,
                    alone=alone,
                    pool=pool,
                )
            )
            if p.mechanism == "recover-missing-groups" and not stats["safe"]:
                blocked, retry = prune_regressions(protected, p, protected_rows, after, trace)
                trials[-1]["retracted"] = blocked
                if retry is not None and not any(o.edits == retry.edits for o in proposals):
                    trials[-1]["retry"] = retry.proposal_id
                    proposals.append(retry)
                    queue.append(retry)
            if (
                stats["safe"]
                and alone["safe"]
                and stats["target_families"] >= 2
                and alone["repairs"]
                and pool["gained"]
                and not pool["lost"]
            ):
                key = (
                    -stats["persistent_wins"],
                    -stats["target_wins"],
                    -stats["success"],
                    stats["lost_relevant"],
                    -len(pool["gained"]),
                    len(h.read(REWRITE)),
                )
                eligible.append((key, h, standalone))
        write_json(out / "retrieval.json", dict(diagnosis=diagnosis, trials=trials))
        if not eligible:
            return done("ABSTAIN_RETRIEVAL")
        _, joint, alone_h = min(eligible, key=lambda v: v[0])
        phase = "verify_alone"
        verify(parent, alone_h, "alone-check", REWRITE)
        phase = "verify_both"
        verify(protected, joint, "both-check", REWRITE)
        (out / "rewrite.yaml").write_text(joint.read(REWRITE))
        return done("ACCEPT_FOR_OFFLINE_COMPARISON")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    discover(cli.parse_args().out)
