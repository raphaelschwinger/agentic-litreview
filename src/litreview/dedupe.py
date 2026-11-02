"""Merge keyword-search and snowballing records, remove duplicates and match against the bibliography.

Two records are the same paper if they share a Semantic Scholar ID, an OpenAlex ID, a DOI, an
arXiv ID, an identical normalised title, or match the same bibliography entry (the last rule
catches preprints and published versions with different titles and IDs).

Writes
    out/merged.jsonl      one record per unique paper (sources, queries, seed links, bib_key, seed)
    out/dedupe_log.json   counts
"""

from __future__ import annotations

from .common import (BibIndex, known_bib, log, normalize_title, read_jsonl, read_seeds, write_json,
                     write_jsonl)
from .config import Project


class UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        self.parent[self.find(a)] = self.find(b)


def merge_records(rows: list[dict], index: BibIndex, seeds: dict[str, str]) -> list[dict]:
    uf = UnionFind(len(rows))
    first: dict[str, int] = {}
    for i, r in enumerate(rows):
        keys = [f"{f}:{r[f]}" for f in ("s2_id", "openalex_id", "doi", "arxiv") if r.get(f)]
        t = normalize_title(r.get("title"))
        if len(t) > 20:  # very short titles ("Introduction") are not identifying
            keys.append(f"title:{t}")
        r["bib_key"] = index.lookup(r)
        if r["bib_key"]:
            keys.append(f"bib:{r['bib_key']}")
        for k in keys:
            if k in first:
                uf.union(i, first[k])
            else:
                first[k] = i

    groups: dict[int, list[dict]] = {}
    for i, r in enumerate(rows):
        groups.setdefault(uf.find(i), []).append(r)

    merged = []
    for members in groups.values():
        m: dict = {"s2_id": None, "openalex_id": None, "doi": None, "arxiv": None, "title": "",
                   "year": None, "venue": "", "citations": 0, "abstract": "", "fields": [],
                   "sources": set(), "queries": set(), "cites_seeds": set(), "cited_by_seeds": set()}
        for r in members:
            for f in ("s2_id", "openalex_id", "doi", "arxiv", "year"):
                m[f] = m[f] or r.get(f)
            for f in ("title", "venue", "abstract"):
                if len(r.get(f) or "") > len(m[f]):
                    m[f] = r[f]
            m["citations"] = max(m["citations"], r.get("citations") or 0)
            m["fields"] = m["fields"] or r.get("fields") or []
            if r["source"] == "snowball":
                if r.get("cited_by_seeds"):
                    m["sources"].add("backward")
                if r.get("cites_seeds"):
                    m["sources"].add("forward")
                m["cites_seeds"].update(r.get("cites_seeds") or [])
                m["cited_by_seeds"].update(r.get("cited_by_seeds") or [])
            else:
                m["sources"].add(r["source"])
                m["queries"].update(r.get("queries") or [])
        for f in ("sources", "queries", "cites_seeds", "cited_by_seeds"):
            m[f] = sorted(m[f])
        m["bib_key"] = next((r["bib_key"] for r in members if r["bib_key"]), None) or index.lookup(m)
        m["seed"] = m["bib_key"] in seeds
        merged.append(m)
    merged.sort(key=lambda r: (-(r["year"] or 0), r["title"]))
    return merged


def run(project: Project) -> None:
    search = read_jsonl(project.out / "search.jsonl")
    snow = read_jsonl(project.out / "snowball.jsonl")
    if not search and not snow:
        raise SystemExit("nothing to merge: run `litreview search` and/or `litreview snowball` first")
    rows = search + snow
    log(f"{len(search)} search + {len(snow)} snowball records")
    merged = merge_records(rows, BibIndex(known_bib(project)), read_seeds(project))
    write_jsonl(project.out / "merged.jsonl", merged)
    stats = {
        "records_in": len(rows),
        "unique": len(merged),
        "duplicates_removed": len(rows) - len(merged),
        "already_in_bib": sum(1 for r in merged if r["bib_key"]),
    }
    write_json(project.out / "dedupe_log.json", stats)
    log(str(stats))
