r"""Numbers for the methods section: PRISMA-style flow, recall check, screening cost.

Recall check: for every seed paper, was it found by the keyword search, and by snowballing from
the *other* seeds? Keyword recall on the seeds estimates how much the queries alone would miss.

Writes
    out/prisma_counts.json   all counts
    out/prisma.md            a Mermaid flow diagram and a summary table (paste into MyST/Markdown)
    <outputs.latex_macros>   optional: the counts as \newcommand macros (\nUnique, \pKeywordRecall, ...)
"""

from __future__ import annotations

import csv
import json
from collections import Counter

from .common import is_kept, log, read_json, read_jsonl
from .config import Project


def screening_cost(project: Project) -> dict:
    reqs = read_jsonl(project.screen_dir / "api_log.jsonl")
    return {"models": sorted({r["model"] for r in reqs if r.get("model")}), "requests": len(reqs),
            "cost_usd": round(sum(r.get("cost") or 0 for r in reqs), 2),
            "date": max((r["time"][:10] for r in reqs), default=None)}


def collect(project: Project) -> dict:
    out = project.out
    search_log, dedupe_log = read_json(out / "search_log.json"), read_json(out / "dedupe_log.json")
    pre_log, seeds = read_json(out / "prescreen_log.json"), read_json(out / "seeds.json")
    merged, snow = read_jsonl(out / "merged.jsonl"), read_jsonl(out / "snowball.jsonl")

    by_bib = {r["bib_key"]: r for r in merged if r.get("bib_key")}
    recall_rows = {}
    for key in seeds:
        r = by_bib.get(key)
        in_kw = bool(r and {"s2", "openalex"} & set(r["sources"]))
        others = set(r["cites_seeds"] + r["cited_by_seeds"]) - {key} if r else set()
        recall_rows[key] = {"keyword": in_kw, "snowball": bool(others)}
    n = len(recall_rows) or 1
    recall = {
        "seeds": len(recall_rows),
        "keyword": sum(v["keyword"] for v in recall_rows.values()),
        "snowball": sum(v["snowball"] for v in recall_rows.values()),
        "either": sum(v["keyword"] or v["snowball"] for v in recall_rows.values()),
        "missed_by_keyword": sorted(k for k, v in recall_rows.items() if not v["keyword"]),
        "missed_by_both": sorted(k for k, v in recall_rows.items() if not (v["keyword"] or v["snowball"])),
    }
    recall["keyword_recall"] = round(recall["keyword"] / n, 3)
    recall["combined_recall"] = round(recall["either"] / n, 3)

    decisions, screened_by, kept_by_cat, first_pass = Counter(), Counter(), Counter(), Counter()
    human = kept = 0
    if project.sheet.exists():
        with project.sheet.open() as f:
            for row in csv.DictReader(f):
                d = row["decision"] or "unscreened"
                decisions[d] += 1
                if row["screened_by"]:
                    screened_by[row["screened_by"]] += 1
                    human += row["screened_by"] not in ("agent", "jev")
                if row.get("first_pass"):
                    first_pass[f"{row['first_pass']}->{d}"] += 1
                if is_kept(row):
                    kept += 1
                    for c in (row["category"] or row["suggested_category"] or "?").split("/"):
                        kept_by_cat[c] += 1

    return {
        "title": project.cfg["title"],
        "search_date": search_log.get("date"),
        "years": search_log.get("years"),
        "queries": search_log.get("queries"),
        "hits_per_query": search_log.get("hits"),
        "identified": {
            "keyword_s2": (search_log.get("unique_records") or {}).get("s2", 0),
            "keyword_openalex": (search_log.get("unique_records") or {}).get("openalex", 0),
            "snowball_backward": sum(1 for r in snow if r["cited_by_seeds"]),
            "snowball_forward": sum(1 for r in snow if r["cites_seeds"]),
        },
        "records_total": dedupe_log.get("records_in"),
        "duplicates_removed": dedupe_log.get("duplicates_removed"),
        "unique_records": dedupe_log.get("unique"),
        "already_in_bib": dedupe_log.get("already_in_bib"),
        "seeds_total": len(seeds),
        "seeds_resolved": sum(1 for v in seeds.values() if v.get("s2_id")),
        "auto_excluded": pre_log.get("auto_excluded"),
        "auto_excluded_by_rule": pre_log.get("auto_excluded_by_rule"),
        "candidates": pre_log.get("candidates"),
        "candidates_tier1": pre_log.get("candidates_tier1"),
        "seed_calibration": pre_log.get("seed_calibration"),
        "decisions": dict(decisions),
        "screened_by": dict(screened_by),
        "stage_b_transitions": dict(first_pass),
        "human_checked": human,
        "screening_cost": screening_cost(project),
        "selection": read_json(out / "selection_log.json"),
        "graph": read_json(out / "graph_log.json"),
        "kept": kept,
        "kept_by_category": dict(kept_by_cat),
        "recall": recall,
    }


def mermaid(c: dict) -> str:
    def f(v) -> str:
        return f"{v:,}" if isinstance(v, int) else str(v if v is not None else "?")
    idn = c["identified"]
    rules = ", ".join(f"{k}: {f(v)}" for k, v in (c.get("auto_excluded_by_rule") or {}).items())
    dec = c["decisions"]
    sel = c.get("selection") or {}
    lines = ["```{mermaid}", "flowchart TD",
             f'  K["Keyword search<br/>{f(idn["keyword_s2"] + idn["keyword_openalex"])} records"] --> M',
             f'  S["Snowballing from {f(c["seeds_total"])} seeds<br/>backward {f(idn["snowball_backward"])}, '
             f'forward {f(idn["snowball_forward"])}"] --> M',
             f'  M["After deduplication<br/>{f(c["unique_records"])} unique"] --> P',
             f'  M -.-> B["Already in the bibliography<br/>{f(c["already_in_bib"])}"]',
             f'  P["Automatic pre-screen"] -.-> X["Auto-excluded {f(c["auto_excluded"])}<br/>{rules}"]',
             f'  P --> C["Title/abstract screening<br/>{f(c["candidates"])} candidates"]',
             f'  C -.-> E["Excluded {f(dec.get("exclude", 0))}, maybe {f(dec.get("maybe", 0))}"]',
             f'  C --> I["Included {f(dec.get("include", 0))}"]']
    if sel:
        lines += [f'  I --> V["Venue/citation selection<br/>kept {f(sel.get("kept"))}"]',
                  f'  V -.-> F["Not selected {f(sel.get("fail", 0))}"]']
    lines.append("```")
    return "\n".join(lines)


def markdown(c: dict) -> str:
    r = c["recall"]
    cal = c.get("seed_calibration") or {}
    cost = c["screening_cost"]
    rows = [("Search date", c["search_date"]), ("Unique records", c["unique_records"]),
            ("Candidates after pre-screen", c["candidates"]),
            ("Seeds passing the pre-screen rules", f"{cal.get('kept_by_rules', '?')}/{cal.get('seeds_in_years', '?')}"),
            ("Decisions", ", ".join(f"{k} {v}" for k, v in c["decisions"].items())),
            ("Screened by", ", ".join(f"{k} {v}" for k, v in c["screened_by"].items())),
            ("Kept for the human check", c["kept"]),
            ("Seeds found by keyword search", f"{r['keyword']}/{r['seeds']} ({r['keyword_recall']:.0%})"),
            ("Seeds found by search or snowballing", f"{r['either']}/{r['seeds']} ({r['combined_recall']:.0%})")]
    if cost["requests"]:
        rows.append(("Jev screening", f"{cost['requests']} requests, ${cost['cost_usd']}, {', '.join(cost['models'])}"))
    if c.get("graph"):
        g = c["graph"]
        rows.append(("Citation graph", f"{g.get('edges')} links, {g.get('clusters')} clusters, core set {g.get('core')}, "
                                       f"{g.get('missing_not_found')} often-cited papers never found by the search"))
    table = ["| | |", "|---|---|", *[f"| {k} | {v} |" for k, v in rows]]
    return "\n".join([f"# Search and screening: {c['title']}", "", mermaid(c), "", *table, ""])


def latex(c: dict) -> str:
    def name(s: str) -> str:  # macro names allow letters only
        digits = {"0": "Zero", "1": "One", "2": "Two", "3": "Three", "4": "Four", "5": "Five", "6": "Six",
                  "7": "Seven", "8": "Eight", "9": "Nine"}
        return "".join(digits.get(ch, ch) for ch in s if ch.isalnum())

    dec, cal, r = c["decisions"], c.get("seed_calibration") or {}, c["recall"]
    sel, g, cost = c.get("selection") or {}, c.get("graph") or {}, c["screening_cost"]
    m = {
        "SearchDate": c["search_date"] or "?", "SearchYears": str(c["years"] or "?").replace("-", "--"),
        "nKwSTwo": c["identified"]["keyword_s2"], "nKwOpenAlex": c["identified"]["keyword_openalex"],
        "nBackward": c["identified"]["snowball_backward"], "nForward": c["identified"]["snowball_forward"],
        "nRecordsTotal": c["records_total"], "nDuplicates": c["duplicates_removed"], "nUnique": c["unique_records"],
        "nInBib": c["already_in_bib"], "nSeeds": c["seeds_total"], "nSeedsResolved": c["seeds_resolved"],
        "nAutoExcluded": c["auto_excluded"], "nCandidates": c["candidates"], "nTierOne": c["candidates_tier1"],
        "pRulesRecall": round(100 * cal.get("kept_by_rules", 0) / max(1, cal.get("seeds_in_years", 0))),
        "nInclude": dec.get("include", 0), "nMaybe": dec.get("maybe", 0), "nExclude": dec.get("exclude", 0),
        "nUnscreened": dec.get("unscreened", 0), "nHumanChecked": c["human_checked"], "nKept": c["kept"],
        "nScreenRequests": cost["requests"], "ScreenCost": f"{cost['cost_usd']:.2f}",
        "ScreenModel": ", ".join(cost["models"]) or "coding agent",
        "nSelectedVenue": sel.get("venue", 0), "nSelectedCitations": sel.get("citations", 0),
        "nSelected": sel.get("kept", 0), "nNotSelected": sel.get("fail", 0),
        "SelectionPerYear": sel.get("citations_per_year", 0),
        "nGraphEdges": g.get("edges", 0), "pGraphCoverage": round(100 * g.get("coverage", 0)),
        "nGraphClusters": g.get("clusters", 0), "nCoreSet": g.get("core", 0),
        "nMissingListed": g.get("missing_listed", 0), "nMissingNotFound": g.get("missing_not_found", 0),
        "nSeedsKeyword": r["keyword"], "nSeedsSnowball": r["snowball"], "nSeedsEither": r["either"],
        "pKeywordRecall": round(100 * r["keyword_recall"]), "pCombinedRecall": round(100 * r["combined_recall"]),
    }
    for rule, v in (c.get("auto_excluded_by_rule") or {}).items():
        m[f"nAuto{name(rule.title())}"] = v
    for qid, v in ((c.get("hits_per_query") or {}).get("s2") or {}).items():
        m[f"nHits{name(qid)}"] = v
    for cat, v in c["kept_by_category"].items():
        m[f"nKept{name(cat)}"] = v

    def fmt(v) -> str:
        return f"{v:,}".replace(",", "{,}") if isinstance(v, int) else str(v)

    lines = ["% Generated by `litreview stats` -- do not edit by hand.", f"% Search date: {c['search_date']}"]
    return "\n".join(lines + [f"\\newcommand{{\\{k}}}{{{fmt(v if v is not None else '?')}}}" for k, v in m.items()]) + "\n"


def run(project: Project) -> dict:
    c = collect(project)
    (project.out / "prisma_counts.json").write_text(json.dumps(c, indent=2) + "\n")
    (project.out / "prisma.md").write_text(markdown(c))
    target = project.path(project.cfg["outputs"].get("latex_macros"))
    if target:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(latex(c))
        log(f"wrote LaTeX macros to {target}")
    log(markdown(c).split("```\n", 2)[-1])
    return c
