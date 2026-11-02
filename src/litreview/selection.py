"""Optional venue/citation selection on the screened includes, before the human check.

LLM screening of a broad search can leave more includes than one person can check. This step
keeps an include if it
  (a) was published at one of `selection.venues` (workshops do not count), recognised from the DBLP
      key, Semantic Scholar's venue record or the venue name, or
  (b) has at least citations_per_year * max(1, full years since publication) citations, counted at
      the search date.
Maybes are not considered unless `selection.consider_maybe` is true. Write the rule into your
methods section as an explicit inclusion criterion, and report the threshold you chose.

Writes
    out/candidates.csv      columns selection (venue | citations | fail | maybe) and selection_note
    out/selection.jsonl     the fetched metadata per paper
    out/selection_log.json  counts per outcome, venue and age
"""

from __future__ import annotations

import collections
import datetime as dt
import math
import re

from .common import log, read_json, read_sheet, s2_batch, s2_client, s2_id_of, write_json, write_jsonl, write_sheet
from .config import Project

FIELDS = "venue,publicationVenue,journal,publicationDate,year,citationCount,externalIds"
WORKSHOP = re.compile(r"workshop", re.I)


def search_date(project: Project) -> dt.date:
    date = read_json(project.out / "search_log.json").get("date")
    return dt.date.fromisoformat(date[:10]) if date else dt.date.today()


def match_venue(paper: dict, venues: dict) -> tuple[str, str] | None:
    """(venue label, evidence) if the paper appeared at one of the venues."""
    dblp = (paper.get("externalIds") or {}).get("DBLP") or ""
    pv = paper.get("publicationVenue") or {}
    names = [(pv.get("name") or "", "S2 venue record")] + [(n, "S2 venue record") for n in pv.get("alternate_names") or []]
    names += [(paper.get("venue") or "", "S2 venue"), ((paper.get("journal") or {}).get("name") or "", "S2 journal")]
    for label, spec in venues.items():
        prefixes = tuple(spec.get("dblp") or ())
        if prefixes and dblp.startswith(prefixes):
            return label, f"DBLP {dblp}"
        pattern = spec.get("pattern")
        for name, source in names:
            if pattern and name and not WORKSHOP.search(name) and re.search(pattern, name, re.I):
                return label, source
    return None


def run(project: Project) -> None:
    cfg = project.cfg["selection"]
    per_year = int(cfg["citations_per_year"])
    venues = cfg.get("venues") or {}
    fields, rows = read_sheet(project)
    considered = ("include", "maybe") if cfg.get("consider_maybe") else ("include",)
    todo = [r for r in rows if r["decision"] in ("include", "maybe")]
    today = search_date(project)
    papers = s2_batch(s2_client(project), [s for r in todo if (s := s2_id_of(r["id"]))], FIELDS)

    stats, by_venue, by_age = collections.Counter(), collections.Counter(), collections.Counter()
    records = []
    for row in rows:
        if row["decision"] not in ("include", "maybe"):
            row["selection"] = row["selection_note"] = ""
            continue
        p = papers.get(s2_id_of(row["id"]) or "")
        if p is None:  # not in S2: fall back to the metadata from the search
            p = {"venue": row["venue"], "citationCount": int(row["citations"] or 0),
                 "year": int(row["year"]) if row["year"] else None}
            stats["unresolved"] += 1
        date = p.get("publicationDate")
        pub = dt.date.fromisoformat(date) if date else dt.date(p.get("year") or today.year, 7, 1)
        age = max(0.0, (today - pub).days / 365.25)
        cites = p.get("citationCount") or 0
        need = per_year * max(1, math.floor(age))
        venue = match_venue(p, venues)
        if row["decision"] not in considered:
            row["selection"], row["selection_note"] = "maybe", f"maybe (not considered); {cites} cites, age {age:.1f}y"
        elif venue:
            row["selection"], row["selection_note"] = "venue", f"{venue[0]} ({venue[1]}); {cites} cites"
            by_venue[venue[0]] += 1
        elif cites >= need:
            row["selection"], row["selection_note"] = "citations", f"{cites} cites, age {age:.1f}y, needed {need}"
        else:
            row["selection"], row["selection_note"] = "fail", f"{cites} cites, age {age:.1f}y, needed {need}; venue: {p.get('venue') or 'n/a'}"
        stats[row["selection"]] += 1
        bucket = "<0.5y" if age < 0.5 else "0.5-1y" if age < 1 else f"{min(math.floor(age), 5)}{'+' if age >= 5 else ''}y"
        by_age[f"{bucket} {'kept' if row['selection'] in ('venue', 'citations') else 'dropped'}"] += 1
        records.append({"id": row["id"], "publication_date": pub.isoformat(), "age_years": round(age, 2),
                        "citations": cites, "required": need, "venue": p.get("venue"),
                        "publication_venue": (p.get("publicationVenue") or {}).get("name"),
                        "dblp": (p.get("externalIds") or {}).get("DBLP"),
                        "selection": row["selection"], "venue_match": venue[0] if venue else None})
    write_sheet(project, fields, rows)
    write_jsonl(project.out / "selection.jsonl", records)
    summary = {"date": today.isoformat(), "screened_in": len(todo), "citations_per_year": per_year,
               "kept": stats["venue"] + stats["citations"], **dict(sorted(stats.items())),
               "by_venue": dict(by_venue.most_common()), "by_age": dict(sorted(by_age.items()))}
    write_json(project.out / "selection_log.json", summary)
    log(f"kept {summary['kept']} of {len(todo)} ({stats['venue']} by venue, {stats['citations']} by citations), "
        f"{stats['fail']} removed")
