"""Keyword search on Semantic Scholar (and OpenAlex if enabled and OPENALEX_API_KEY is set).

Every entry of `search.queries` is one query in Semantic Scholar bulk-search syntax
(`+` AND, `|` OR, `"..."` phrase, `word*` prefix, `( )` grouping). `{name}` inserts the term
group `search.blocks.name`, so shared groups are written once.

Writes
    out/search.jsonl        one record per (source, paper), with the query ids that found it
    out/search_log.json     date, full query strings and hit counts per source and query
    out/raw/<source>/...    raw API pages
"""

from __future__ import annotations

import datetime as dt
import json
import re

from .common import (OPENALEX_API, S2_API, S2_FIELDS, log, openalex_client, record_from_openalex,
                     record_from_s2, s2_client, write_json, write_jsonl)
from .config import Project


def build_queries(search_cfg: dict) -> dict[str, str]:
    blocks = search_cfg.get("blocks") or {}

    def expand(q: str, qid: str) -> str:
        def sub(m):
            name = m.group(1)
            if name not in blocks:
                raise SystemExit(f"query {qid}: unknown block {{{name}}} (define it under search.blocks)")
            return " ".join(str(blocks[name]).split())
        return " ".join(re.sub(r"\{(\w+)\}", sub, str(q)).split())

    queries = {qid: expand(q, qid) for qid, q in (search_cfg.get("queries") or {}).items()}
    if not queries:
        raise SystemExit("no queries in review.yaml (search.queries)")
    return queries


def search_s2(project: Project, client, qid: str, query: str) -> list[dict]:
    cfg = project.cfg["search"]
    params = {"query": query, "fields": S2_FIELDS}
    if cfg.get("years"):
        params["year"] = str(cfg["years"])
    if cfg.get("fields_of_study"):
        params["fieldsOfStudy"] = cfg["fields_of_study"]
    out, token, page = [], None, 0
    while True:
        p = dict(params, **({"token": token} if token else {}))
        data = client.request("GET", f"{S2_API}/paper/search/bulk", params=p)
        raw = project.out / "raw" / "s2" / f"{qid}-{page:03d}.json"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(json.dumps(data))
        out.extend(data.get("data") or [])
        if page == 0:
            log(f"  S2 {qid}: total={data.get('total')}")
        token = data.get("token")
        page += 1
        if not token:
            return out


def to_openalex_query(query: str) -> str:
    """Translate S2 bulk syntax into OpenAlex boolean search syntax."""
    q = query.replace(" + ", " AND ").replace(" | ", " OR ")
    return re.sub(r"(\w+)\*", r"\1", q)  # OpenAlex stems words itself; no prefix operator


def search_openalex(project: Project, client, qid: str, query: str) -> list[dict]:
    years = str(project.cfg["search"].get("years") or "")
    flt = f"title_and_abstract.search:{to_openalex_query(query)},language:en"
    if "-" in years:
        flt += f",publication_year:{years}"
    params = {"filter": flt, "per-page": 200, "cursor": "*", "api_key": client.api_key}
    out, page = [], 0
    while True:
        data = client.request("GET", f"{OPENALEX_API}/works", params=params)
        raw = project.out / "raw" / "openalex" / f"{qid}-{page:03d}.json"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(json.dumps(data))
        if page == 0:
            log(f"  OpenAlex {qid}: total={data['meta']['count']}")
        out.extend(data.get("results") or [])
        cursor = data["meta"].get("next_cursor")
        page += 1
        if not cursor or not data.get("results"):
            return out
        params["cursor"] = cursor


def run(project: Project, only: list[str] | None = None) -> None:
    cfg = project.cfg["search"]
    queries = build_queries(cfg)
    if only:
        queries = {k: v for k, v in queries.items() if k in only}
    s2 = s2_client(project)
    oa = openalex_client(project) if cfg.get("openalex") else None
    if cfg.get("openalex") and oa is None:
        log("OpenAlex skipped: set OPENALEX_API_KEY to enable it")

    records: dict[tuple[str, str], dict] = {}
    counts: dict[str, dict[str, int]] = {"s2": {}, "openalex": {}}
    for qid, q in queries.items():
        log(f"query {qid}: {q}")
        hits = search_s2(project, s2, qid, q)
        counts["s2"][qid] = len(hits)
        for p in hits:
            rec = record_from_s2(p)
            records.setdefault(("s2", rec["s2_id"]), dict(rec, source="s2", queries=[]))["queries"].append(qid)
        if oa is not None:
            hits = search_openalex(project, oa, qid, q)
            counts["openalex"][qid] = len(hits)
            for w in hits:
                rec = record_from_openalex(w)
                key = ("openalex", rec["openalex_id"])
                records.setdefault(key, dict(rec, source="openalex", queries=[]))["queries"].append(qid)

    write_jsonl(project.out / "search.jsonl", records.values())
    write_json(project.out / "search_log.json", {
        "date": dt.date.today().isoformat(),
        "years": cfg.get("years"),
        "fields_of_study": cfg.get("fields_of_study"),
        "queries": queries,
        "hits": counts,
        "unique_records": {src: sum(1 for s, _ in records if s == src) for src in ("s2", "openalex")},
    })
    log(f"wrote {len(records)} records to out/search.jsonl")
