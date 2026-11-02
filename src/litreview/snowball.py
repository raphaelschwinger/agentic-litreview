"""Backward and forward snowballing from the seed papers via Semantic Scholar (one iteration).

Each seed is resolved to a Semantic Scholar paper, in this order:
  1. arXiv ID or DOI from its BibTeX entry (one batch request),
  2. title match against the keyword-search results (out/search.jsonl, no request),
  3. Semantic Scholar title match (/paper/search/match, one request per seed).
Its references (backward) and citations (forward) are then fetched with the batch endpoint.

Writes
    out/seeds.json          citekey -> {category, s2_id, title, year, resolved_by}
    out/snowball.jsonl      one record per paper found, with the seeds it cites / is cited by
"""

from __future__ import annotations

from rapidfuzz import fuzz, process

from .common import (S2_API, S2_FIELDS, known_bib, log, normalize_title, read_jsonl, read_seeds,
                     record_from_s2, s2_client, write_json, write_jsonl)
from .config import Project

LINK_SUBFIELDS = ["paperId", "title", "year", "venue", "externalIds", "citationCount", "abstract",
                  "fieldsOfStudy"]
SEED_TITLE_THRESHOLD = 90
S2_CITATION_CAP = 9999


def resolve_seeds(project: Project, client, seeds: dict[str, str], bib: dict[str, dict]) -> dict[str, dict]:
    resolved: dict[str, dict] = {}

    def ok(key: str, p: dict, how: str) -> None:
        resolved[key] = {"category": seeds[key], "s2_id": p.get("paperId") or p.get("s2_id"),
                         "title": p["title"], "year": p.get("year"), "resolved_by": how}

    # 1. identifiers from the BibTeX entry
    by_id: dict[str, str] = {}
    for key in seeds:
        e = bib.get(key)
        if e is None:
            resolved[key] = {"category": seeds[key], "s2_id": None, "resolved_by": "missing-in-bib"}
        elif e["arxiv"]:
            by_id[f"ARXIV:{e['arxiv']}"] = key
        elif e["doi"]:
            by_id[f"DOI:{e['doi']}"] = key
    ids = list(by_id)
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        papers = client.request("POST", f"{S2_API}/paper/batch", params={"fields": S2_FIELDS},
                                body={"ids": chunk})
        for pid, p in zip(chunk, papers):
            if p:
                ok(by_id[pid], p, pid.split(":")[0].lower())

    # 2. title match against the keyword-search records
    search = {normalize_title(r["title"]): r for r in read_jsonl(project.out / "search.jsonl") if r.get("s2_id")}
    titles = list(search)
    for key in seeds:
        if key in resolved or not titles:
            continue
        hit = process.extractOne(normalize_title(bib[key]["title"]), titles, scorer=fuzz.ratio,
                                 score_cutoff=SEED_TITLE_THRESHOLD)
        if hit:
            ok(key, search[hit[0]], "title-search-results")

    # 3. Semantic Scholar title match
    for key in seeds:
        if key in resolved:
            continue
        title = bib[key]["title"]
        data = client.request("GET", f"{S2_API}/paper/search/match",
                              params={"query": normalize_title(title), "fields": S2_FIELDS}, allow_404=True)
        p = ((data or {}).get("data") or [None])[0]
        if p and fuzz.ratio(normalize_title(p["title"]), normalize_title(title)) >= SEED_TITLE_THRESHOLD:
            ok(key, p, "title-match")
        else:
            resolved[key] = {"category": seeds[key], "s2_id": None, "title": title, "resolved_by": "unresolved"}
    return resolved


def fetch_links(client, s2_ids: list[str], forward: bool, backward: bool) -> dict[str, dict]:
    """{s2_id: {"citations": [...], "references": [...]}} via the batch endpoint.

    The batch endpoint rejects responses above a size limit; the chunk is then split, and a
    single paper that is still too large is fetched page by page.
    """
    fields = ["paperId"]
    if forward:
        fields += [f"citations.{f}" for f in LINK_SUBFIELDS]
    if backward:
        fields += [f"references.{f}" for f in LINK_SUBFIELDS]
    try:
        papers = client.request("POST", f"{S2_API}/paper/batch", params={"fields": ",".join(fields)},
                                body={"ids": s2_ids})
        return {sid: p or {} for sid, p in zip(s2_ids, papers)}
    except RuntimeError as e:
        if "maximum size" not in str(e):
            raise
    if len(s2_ids) > 1:
        mid = len(s2_ids) // 2
        return {**fetch_links(client, s2_ids[:mid], forward, backward),
                **fetch_links(client, s2_ids[mid:], forward, backward)}
    sid = s2_ids[0]
    return {sid: {"citations": fetch_paged(client, sid, "citations") if forward else [],
                  "references": fetch_paged(client, sid, "references") if backward else []}}


def fetch_paged(client, s2_id: str, direction: str) -> list[dict]:
    inner = "citedPaper" if direction == "references" else "citingPaper"
    out, offset = [], 0
    while offset < S2_CITATION_CAP:
        data = client.request("GET", f"{S2_API}/paper/{s2_id}/{direction}",
                              params={"fields": ",".join(LINK_SUBFIELDS), "offset": offset,
                                      "limit": min(1000, S2_CITATION_CAP - offset)}, allow_404=True)
        if not data:
            break
        out.extend(d[inner] for d in data.get("data") or [] if d.get(inner))
        if "next" not in data:
            break
        offset = data["next"]
    return out


def run(project: Project) -> None:
    cfg = project.cfg["snowball"]
    client = s2_client(project)
    seeds = read_seeds(project)
    if not seeds:
        raise SystemExit("no seeds: put known-relevant papers into the seeds BibTeX file (seeds.bib in review.yaml)")
    log(f"{len(seeds)} seeds")
    resolved = resolve_seeds(project, client, seeds, known_bib(project))
    write_json(project.out / "seeds.json", resolved)
    bad = [k for k, v in resolved.items() if not v["s2_id"]]
    log(f"resolved {len(seeds) - len(bad)}/{len(seeds)}" + (f"; unresolved (add an arXiv URL or DOI): {bad}" if bad else ""))

    records: dict[str, dict] = {}

    def add(p: dict, seed: str, field: str) -> None:
        if not p or not p.get("paperId"):
            return
        rec = records.setdefault(p["paperId"], dict(record_from_s2(p), source="snowball",
                                                    cited_by_seeds=[], cites_seeds=[]))
        if seed not in rec[field]:
            rec[field].append(seed)

    todo = [(k, v["s2_id"]) for k, v in resolved.items() if v["s2_id"]]
    capped = []
    chunk_size = int(cfg.get("chunk") or 5)
    for i in range(0, len(todo), chunk_size):
        chunk = todo[i:i + chunk_size]
        log(f"links for seeds {i + 1}-{i + len(chunk)} of {len(todo)}")
        links = fetch_links(client, [sid for _, sid in chunk], cfg.get("forward", True), cfg.get("backward", True))
        for key, sid in chunk:
            p = links.get(sid) or {}
            for q in p.get("references") or []:
                add(q, key, "cited_by_seeds")
            cits = p.get("citations") or []
            if len(cits) >= S2_CITATION_CAP:
                capped.append(key)
            for q in cits:
                add(q, key, "cites_seeds")
    if capped:
        log(f"WARNING: citation list truncated at {S2_CITATION_CAP} for {capped}")

    write_jsonl(project.out / "snowball.jsonl", records.values())
    n_back = sum(1 for r in records.values() if r["cited_by_seeds"])
    n_fwd = sum(1 for r in records.values() if r["cites_seeds"])
    log(f"wrote {len(records)} records (backward: {n_back}, forward: {n_fwd})")
