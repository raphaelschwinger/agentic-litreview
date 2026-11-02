"""Where the project stands, and the next command to run."""

from __future__ import annotations

import collections
import csv

from . import extract, screen
from .common import is_kept, read_json, read_seeds
from .config import Project


def steps(project: Project) -> list[tuple[str, bool, str, str]]:
    """(step, done, detail, next command) in pipeline order."""
    out = project.out
    cfg = project.cfg
    seeds = read_seeds(project)
    crit = project.path(cfg["screening"]["instructions"])
    has_criteria = bool(crit and crit.exists() and "TODO" not in crit.read_text())
    s = [("criteria.md and review.yaml written", has_criteria and bool(cfg["search"]["queries"]),
          f"{len(cfg['search']['queries'])} queries, {len(seeds)} seeds",
          "write criteria.md, the queries and the seeds (see AGENTS.md: 'Set up a review')")]
    s.append(("keyword search", (out / "search.jsonl").exists(),
              str(read_json(out / "search_log.json").get("hits", {}).get("s2", "")), "litreview search"))
    s.append(("snowballing", (out / "snowball.jsonl").exists() or not seeds,
              f"{sum(1 for v in read_json(out / 'seeds.json').values() if v.get('s2_id'))}/{len(seeds)} seeds resolved",
              "litreview snowball"))
    s.append(("deduplication", (out / "merged.jsonl").exists(), str(read_json(out / "dedupe_log.json")), "litreview dedupe"))
    pre = read_json(out / "prescreen_log.json")
    s.append(("automatic pre-screen", project.sheet.exists(),
              f"{pre.get('candidates')} candidates, seed calibration "
              f"{(pre.get('seed_calibration') or {}).get('kept_by_rules')}/{(pre.get('seed_calibration') or {}).get('seeds_in_years')}",
              "litreview prescreen"))
    if not project.sheet.exists():
        return s
    with project.sheet.open() as f:
        rows = list(csv.DictReader(f))
    dec = collections.Counter(r["decision"] or "unscreened" for r in rows)
    pend = screen.pending_batches(project)
    unbatched = dec["unscreened"] - sum(n - d for _, n, d in pend)
    backend = cfg["screening"]["backend"]
    if unbatched > 0:
        nxt = "litreview screen prepare"
    elif pend and backend == "agent":
        nxt = "ask your agent to screen the pending batches (AGENTS.md), then: litreview screen merge"
    elif pend:
        nxt = "litreview screen jev && litreview screen merge"
    else:
        nxt = "litreview screen merge"
    s.append(("title/abstract screening", dec["unscreened"] == 0,
              f"{dict(dec)}; {len(pend)} batches pending", nxt))
    if cfg["selection"]["enabled"]:
        s.append(("venue/citation selection", any(r.get("selection") for r in rows),
                  str({k: v for k, v in read_json(out / "selection_log.json").items() if k in ('kept', 'fail')}),
                  "litreview select"))
    kept = sum(1 for r in rows if is_kept(r))
    s.append(("citation graph and core set", (out / "graph_log.json").exists(),
              f"{kept} kept papers", "litreview graph"))
    human = sum(1 for r in rows if is_kept(r) and r["screened_by"] not in ("agent", "jev"))
    s.append(("human check of the kept papers", kept > 0 and human >= kept,
              f"{human}/{kept} checked (set screened_by to your initials)",
              "open out/candidates.csv, filter core = yes first, correct decisions"))
    if cfg["extraction"]["columns"]:
        s.append(("full texts", (out / "fulltext_index.json").exists(), "", "litreview fulltext"))
        s.append(("data extraction", (out / "extraction.csv").exists(),
                  f"{len(extract.pending(project, False))} batches pending",
                  "litreview extract prepare, then your agent or `litreview extract jev`, then litreview extract merge"))
    s.append(("counts for the paper", (out / "prisma_counts.json").exists(), "", "litreview stats"))
    return s


def run(project: Project) -> None:
    print(f"{project.cfg['title']}  ({project.root})\n")
    nxt = None
    for name, done, detail, cmd in steps(project):
        print(f"  [{'x' if done else ' '}] {name:34s} {detail}")
        if not done and nxt is None:
            nxt = cmd
    print(f"\nnext: {nxt}" if nxt else "\nall steps done; rerun `litreview stats` after any change")
