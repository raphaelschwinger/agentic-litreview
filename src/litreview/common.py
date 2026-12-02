"""Shared helpers: cached HTTP client, record normalisation, BibTeX reading, the screening sheet."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

import requests

from .config import Project

S2_API = "https://api.semanticscholar.org/graph/v1"
OPENALEX_API = "https://api.openalex.org"
S2_FIELDS = "paperId,title,year,venue,externalIds,citationCount,abstract,fieldsOfStudy,publicationTypes"

# Title similarity (rapidfuzz ratio, 0-100) above which two records are the same paper.
TITLE_MATCH_THRESHOLD = 92


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- HTTP

class Client:
    """GET/POST with an on-disk cache, a minimum interval between requests and retry on 429/5xx."""

    def __init__(self, cache_dir: Path, min_interval: float, headers: dict | None = None):
        self.cache_dir = cache_dir
        self.min_interval = min_interval
        self.session = requests.Session()
        if headers:
            self.session.headers.update(headers)
        self._last = 0.0
        self.api_key: str | None = None
        self.max_attempts = 15
        cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, method: str, url: str, params: dict | None, body) -> Path:
        key = json.dumps([method, url, params or {}, body], sort_keys=True)
        return self.cache_dir / (hashlib.sha1(key.encode()).hexdigest() + ".json")

    def request(self, method: str, url: str, params: dict | None = None, body=None,
                cache: bool = True, allow_404: bool = False):
        path = self._cache_path(method, url, params, body)
        if cache and path.exists():
            return json.loads(path.read_text())
        for attempt in range(self.max_attempts):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.session.request(method, url, params=params, json=body, timeout=60)
            except requests.RequestException as e:
                log(f"  network error ({e}); retry {attempt + 1}")
                time.sleep(2 ** min(attempt, 6))
                continue
            if r.status_code == 200:
                data = r.json()
                if cache:
                    path.write_text(json.dumps(data))
                return data
            if r.status_code == 404 and allow_404:
                if cache:
                    path.write_text("null")
                return None
            if r.status_code in (429, 500, 502, 503, 504):
                backoff = min(60, 2 ** (attempt + 1))
                log(f"  HTTP {r.status_code}; backing off {backoff}s")
                time.sleep(backoff)
                continue
            raise RuntimeError(f"HTTP {r.status_code} for {r.url}: {r.text[:300]}")
        raise RuntimeError(f"giving up on {url} {params}")


def s2_client(project: Project) -> Client:
    key = os.environ.get("S2_API_KEY")
    # Unauthenticated requests share a global pool; stay well below it.
    return Client(project.cache_dir, min_interval=1.1 if key else 1.5,
                  headers={"x-api-key": key} if key else None)


def openalex_client(project: Project) -> Client | None:
    key = os.environ.get("OPENALEX_API_KEY")
    if not key:
        return None
    c = Client(project.cache_dir, min_interval=0.2)
    c.api_key = key
    return c


def s2_batch(client: Client, ids: list[str], fields: str, chunk: int = 500) -> dict[str, dict]:
    """POST /paper/batch in chunks; returns {requested id: paper} for the ids S2 knows."""
    out = {}
    for k in range(0, len(ids), chunk):
        part = ids[k:k + chunk]
        papers = client.request("POST", f"{S2_API}/paper/batch", params={"fields": fields}, body={"ids": part})
        out.update({sid: p for sid, p in zip(part, papers) if p})
        if len(ids) > chunk:
            log(f"  fetched {min(k + chunk, len(ids))}/{len(ids)}")
    return out


# --------------------------------------------------------------------------- records

def normalize_title(title: str | None) -> str:
    if not title:
        return ""
    t = unicodedata.normalize("NFKD", title)
    t = t.encode("ascii", "ignore").decode()
    t = re.sub(r"[{}\\$]", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t.lower())
    return re.sub(r"\s+", " ", t).strip()


def normalize_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    doi = doi.strip().lower()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
    return doi or None


def normalize_arxiv(aid: str | None) -> str | None:
    if not aid:
        return None
    m = re.search(r"(\d{4}\.\d{4,5})", aid)
    return m.group(1) if m else None


def record_from_s2(p: dict) -> dict:
    ext = p.get("externalIds") or {}
    return {
        "s2_id": p.get("paperId"),
        "openalex_id": None,
        "title": p.get("title") or "",
        "year": p.get("year"),
        "venue": p.get("venue") or "",
        "doi": normalize_doi(ext.get("DOI")),
        "arxiv": normalize_arxiv(ext.get("ArXiv")),
        "citations": p.get("citationCount") or 0,
        "abstract": p.get("abstract") or "",
        "fields": p.get("fieldsOfStudy") or [],
    }


def record_from_openalex(w: dict) -> dict:
    abstract = ""
    inv = w.get("abstract_inverted_index")
    if inv:
        pos = {i: word for word, idxs in inv.items() for i in idxs}
        abstract = " ".join(pos[i] for i in sorted(pos))
    arxiv = None
    for loc in w.get("locations") or []:
        url = (loc.get("landing_page_url") or "") + " " + (loc.get("pdf_url") or "")
        if "arxiv.org" in url:
            arxiv = normalize_arxiv(url)
            break
    src = ((w.get("primary_location") or {}).get("source") or {})
    return {
        "s2_id": None,
        "openalex_id": (w.get("id") or "").rsplit("/", 1)[-1],
        "title": w.get("display_name") or w.get("title") or "",
        "year": w.get("publication_year"),
        "venue": src.get("display_name") or "",
        "doi": normalize_doi(w.get("doi")),
        "arxiv": arxiv,
        "citations": w.get("cited_by_count") or 0,
        "abstract": abstract,
        "fields": [],
    }


def record_id(r: dict) -> str:
    if r.get("s2_id"):
        return f"S2:{r['s2_id']}"
    if r.get("openalex_id"):
        return f"OA:{r['openalex_id']}"
    return f"DOI:{r['doi']}"


def record_url(r: dict) -> str:
    if r.get("arxiv"):
        return f"https://arxiv.org/abs/{r['arxiv']}"
    if r.get("doi"):
        return f"https://doi.org/{r['doi']}"
    if r.get("s2_id"):
        return f"https://www.semanticscholar.org/paper/{r['s2_id']}"
    return f"https://openalex.org/{r['openalex_id']}"


def s2_id_of(row_id: str) -> str | None:
    """The Semantic Scholar paper id of a sheet id (`S2:<id>`), else None."""
    return row_id[3:] if row_id.startswith("S2:") else None


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def read_json(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


# --------------------------------------------------------------------------- BibTeX

_ENTRY_RE = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", re.MULTILINE)


def _field(body: str, name: str) -> str | None:
    m = re.search(rf"(?im)^\s*{name}\s*=\s*", body)
    if not m:
        return None
    i = m.end()
    if i < len(body) and body[i] == "{":
        depth, j = 0, i
        while j < len(body):
            if body[j] == "{":
                depth += 1
            elif body[j] == "}":
                depth -= 1
                if depth == 0:
                    return re.sub(r"\s+", " ", body[i + 1:j]).strip()
            j += 1
        return None
    if i < len(body) and body[i] == '"':
        j = body.find('"', i + 1)
        return body[i + 1:j].strip()
    m2 = re.match(r"[^,\n]+", body[i:])
    return m2.group(0).strip() if m2 else None


def read_bib(path: Path | None) -> dict[str, dict]:
    """{citekey: {type, title, year, doi, arxiv, url}} for every entry; {} if there is no file."""
    if not path or not path.exists():
        return {}
    text = path.read_text()
    starts = [m for m in _ENTRY_RE.finditer(text) if m.group(1).lower() not in ("comment", "string", "preamble")]
    entries = {}
    for k, m in enumerate(starts):
        end = starts[k + 1].start() if k + 1 < len(starts) else len(text)
        body = text[m.end():end]
        url = _field(body, "url") or ""
        eprint = _field(body, "eprint") or _field(body, "volume") or ""
        year = _field(body, "year")
        entries[m.group(2)] = {
            "type": m.group(1).lower(),
            "title": _field(body, "title") or "",
            "year": int(year) if year and year.isdigit() else None,
            "doi": normalize_doi(_field(body, "doi")),
            "arxiv": normalize_arxiv(url) if "arxiv" in url.lower() else normalize_arxiv(eprint),
            "url": url,
        }
    return entries


def known_bib(project: Project) -> dict[str, dict]:
    """The project bibliography and the seed bibliography together (both count as already known)."""
    return {**read_bib(project.path(project.cfg["seeds"].get("bib"))), **read_bib(project.path(project.cfg.get("bib")))}


def read_seeds(project: Project) -> dict[str, str]:
    """Seed citekeys -> category ('' if none given). Every entry of seeds.bib is a seed."""
    seeds_cfg = project.cfg["seeds"]
    cats = seeds_cfg.get("categories") or {}
    keys = list(read_bib(project.path(seeds_cfg.get("bib"))))
    keys += [k for k in seeds_cfg.get("keys") or [] if k not in keys]
    return {k: cats.get(k, "") for k in keys}


class BibIndex:
    """Look up whether a record is already in the bibliography (DOI, arXiv ID, then fuzzy title)."""

    def __init__(self, bib: dict[str, dict]):
        self.by_doi = {e["doi"]: k for k, e in bib.items() if e["doi"]}
        self.by_arxiv = {e["arxiv"]: k for k, e in bib.items() if e["arxiv"]}
        self.titles = {normalize_title(e["title"]): k for k, e in bib.items() if e["title"]}
        self._title_list = list(self.titles)

    def lookup(self, rec: dict) -> str | None:
        from rapidfuzz import fuzz, process
        if rec.get("doi") and rec["doi"] in self.by_doi:
            return self.by_doi[rec["doi"]]
        if rec.get("arxiv") and rec["arxiv"] in self.by_arxiv:
            return self.by_arxiv[rec["arxiv"]]
        t = normalize_title(rec.get("title"))
        if not t or not self._title_list:
            return None
        if t in self.titles:
            return self.titles[t]
        hit = process.extractOne(t, self._title_list, scorer=fuzz.ratio, score_cutoff=TITLE_MATCH_THRESHOLD)
        return self.titles[hit[0]] if hit else None


# --------------------------------------------------------------------------- screening sheet

SHEET_COLUMNS = ["id", "title", "year", "venue", "url", "citations", "sources", "queries",
                 "cites_seeds", "cited_by_seeds", "score", "tier", "suggested_category",
                 "decision", "category", "criterion", "note", "screened_by", "first_pass",
                 "selection", "selection_note", "local_cites", "pagerank", "core_score", "cluster", "core"]
# Columns that are filled after the pipeline and kept across reruns of `prescreen`.
MANUAL_COLUMNS = SHEET_COLUMNS[SHEET_COLUMNS.index("decision"):]
KEPT = ("venue", "citations")  # values of `selection` for papers that go to the human check


def read_sheet(project: Project) -> tuple[list[str], list[dict]]:
    if not project.sheet.exists():
        raise SystemExit("out/candidates.csv does not exist yet; run `litreview prescreen` first")
    with project.sheet.open() as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def write_sheet(project: Project, fields: list[str], rows: list[dict]) -> None:
    with project.sheet.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def is_kept(row: dict) -> bool:
    """A paper goes to the human check: included and passed the selection (or no selection run)."""
    if row.get("selection"):
        return row["selection"] in KEPT
    return row.get("decision") == "include"
