"""Automatic pre-screen of the merged records, ranking, and the screening sheet.

A record that is not already in the bibliography passes if
  - it has a title and was published in or after `prescreen.year_min` (rule `year`),
  - its title + abstract match every regex in `prescreen.require` (one rule per entry), and
  - no rule in `prescreen.exclude` fires (`match` matches and `unless`, if given, does not).
Records without an abstract are judged on the title only; they also pass if they are linked to
>= `rescue_seed_links` seeds, match at least one `require` rule and no `exclude` rule.

The rules should be conservative: they only remove what is clearly out of scope. The seed papers
are relevant by construction, so the share of seeds that survive the rules (seed calibration in
out/prescreen_log.json) estimates their recall. Keep it above ~95 %.

Passing records are ranked by

    score = 2 * (seed links) + 3 * [found by keyword search] + (number of queries) + log10(1 + citations)

and split into tier 1 (score >= priority_score) and tier 2. Decisions already in the sheet are kept.

Writes
    out/candidates.csv      the screening sheet
    out/candidates.jsonl    the same records with abstracts (input for the screening)
    out/auto_excluded.csv   every removed record with its rule, for auditing
    out/prescreen_log.json  counts per rule, tiers, seed calibration
"""

from __future__ import annotations

import csv
import math
import re

from .common import (MANUAL_COLUMNS, SHEET_COLUMNS, log, read_jsonl, record_id, record_url, write_json,
                     write_jsonl)
from .config import Project


class Rules:
    def __init__(self, project: Project):
        cfg = project.cfg["prescreen"]
        self.year_min = project.year_min
        self.require = {k: re.compile(v, re.I) for k, v in (cfg.get("require") or {}).items()}
        self.exclude = {k: (re.compile(v["match"], re.I), re.compile(v["unless"], re.I) if v.get("unless") else None)
                        for k, v in (cfg.get("exclude") or {}).items()}
        self.rescue = int(cfg.get("rescue_seed_links") or 0)
        self.priority = float(cfg.get("priority_score") or 0)
        self.hints = {k: re.compile(v, re.I) for k, v in (cfg.get("category_hints") or {}).items()}

    def check(self, r: dict) -> str | None:
        """The exclusion reason (`rule: detail`), or None if the record passes."""
        if not r.get("title"):
            return "year: no title"
        if self.year_min and (not r.get("year") or r["year"] < self.year_min):
            return f"year: before {self.year_min} or no year"
        text = f"{r['title']} {r.get('abstract') or ''}"
        failed = [k for k, rx in self.require.items() if not rx.search(text)]
        fired = [k for k, (m, unless) in self.exclude.items() if m.search(text) and not (unless and unless.search(text))]
        if not failed and not fired:
            return None
        if not r.get("abstract") and not fired and self.rescue:
            links = len(r.get("cites_seeds") or []) + len(r.get("cited_by_seeds") or [])
            if links >= self.rescue and len(failed) < len(self.require):
                return None
        if failed:
            return f"{failed[0]}: no match for require.{failed[0]}"
        return f"{fired[0]}: exclude.{fired[0]}"

    def score(self, r: dict) -> float:
        links = len(r["cites_seeds"]) + len(r["cited_by_seeds"])
        keyword = 3 if {"s2", "openalex"} & set(r["sources"]) else 0
        return round(2 * links + keyword + len(r["queries"]) + math.log10(1 + (r["citations"] or 0)), 2)

    def suggest_category(self, r: dict) -> str:
        if not self.hints:
            return ""
        text = f"{r['title']} {r.get('abstract') or ''}"
        # title matches count double
        hits = {c: len(rx.findall(text)) + 2 * len(rx.findall(r["title"])) for c, rx in self.hints.items()}
        best = max(hits.values())
        return "/".join(c for c, h in hits.items() if h == best) if best else ""


def seed_calibration(rules: Rules, merged: list[dict]) -> dict:
    """How many seeds survive the rules and the tier-1 cut-off, scored without their links to themselves."""
    seeds = [r for r in merged if r["seed"] and (not rules.year_min or (r["year"] or 0) >= rules.year_min)]
    kept = [r for r in seeds if not rules.check(r)]

    def own_score(r: dict) -> float:
        k = r["bib_key"]
        return rules.score(dict(r, cites_seeds=[x for x in r["cites_seeds"] if x != k],
                                cited_by_seeds=[x for x in r["cited_by_seeds"] if x != k]))

    tier1 = [r for r in kept if own_score(r) >= rules.priority]
    return {"seeds_in_years": len(seeds), "kept_by_rules": len(kept), "kept_by_cutoff": len(tier1),
            "missed_by_rules": sorted(f"{r['bib_key']} ({rules.check(r)})" for r in seeds if rules.check(r))}


def run(project: Project) -> None:
    merged = read_jsonl(project.out / "merged.jsonl")
    if not merged:
        raise SystemExit("out/merged.jsonl is missing; run `litreview dedupe` first")
    rules = Rules(project)
    previous: dict[str, dict] = {}
    if project.sheet.exists():
        with project.sheet.open() as f:
            previous = {row["id"]: row for row in csv.DictReader(f)}

    passed, excluded = [], []
    for r in merged:
        if r["bib_key"]:
            continue
        reason = rules.check(r)
        (excluded.append((r, reason)) if reason else passed.append(r))
    passed.sort(key=rules.score, reverse=True)

    rows = []
    for r in passed:
        rid, s = record_id(r), rules.score(r)
        row = {"id": rid, "title": r["title"], "year": r["year"], "venue": r["venue"], "url": record_url(r),
               "citations": r["citations"], "sources": ";".join(r["sources"]), "queries": ";".join(r["queries"]),
               "cites_seeds": ";".join(r["cites_seeds"]), "cited_by_seeds": ";".join(r["cited_by_seeds"]),
               "score": s, "tier": 1 if s >= rules.priority else 2, "suggested_category": rules.suggest_category(r)}
        for c in MANUAL_COLUMNS:
            row[c] = (previous.get(rid) or {}).get(c, "")
        rows.append(row)

    project.out.mkdir(parents=True, exist_ok=True)
    with project.sheet.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SHEET_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    write_jsonl(project.out / "candidates.jsonl",
                ({"id": record_id(r), "title": r["title"], "year": r["year"], "venue": r["venue"],
                  "abstract": r.get("abstract") or "", "arxiv": r.get("arxiv"), "doi": r.get("doi")}
                 for r in passed))
    with (project.out / "auto_excluded.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "title", "year", "sources", "reason"])
        for r, reason in excluded:
            w.writerow([record_id(r), r["title"], r["year"], ";".join(r["sources"]), reason])

    by_rule: dict[str, int] = {}
    for _, reason in excluded:
        k = reason.split(":")[0]
        by_rule[k] = by_rule.get(k, 0) + 1
    stats = {"not_in_bib": len(passed) + len(excluded), "auto_excluded": len(excluded),
             "auto_excluded_by_rule": dict(sorted(by_rule.items())), "candidates": len(passed),
             "priority_score": rules.priority,
             "candidates_tier1": sum(1 for row in rows if row["tier"] == 1),
             "seed_calibration": seed_calibration(rules, merged),
             "decisions_kept": sum(1 for row in rows if row["decision"])}
    write_json(project.out / "prescreen_log.json", stats)
    cal = stats["seed_calibration"]
    log(f"{len(passed)} candidates ({stats['candidates_tier1']} tier 1), {len(excluded)} auto-excluded "
        f"{stats['auto_excluded_by_rule']}")
    if cal["seeds_in_years"]:
        share = cal["kept_by_rules"] / cal["seeds_in_years"]
        log(f"seed calibration: {cal['kept_by_rules']}/{cal['seeds_in_years']} seeds pass the rules ({share:.0%}), "
            f"{cal['kept_by_cutoff']} reach tier 1")
        if share < 0.95:
            log(f"  WARNING: the rules lose seeds, loosen them: {cal['missed_by_rules']}")
