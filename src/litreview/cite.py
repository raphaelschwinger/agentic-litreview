"""Citation audit of a paper: is every reference correct, filed, and the right one to cite?

Run inside a paper repository (a folder with a `references.bib`, optionally a `citeaudit.yaml`).
Every step reads the files of the previous one and skips work whose inputs did not change, so
`litreview cite all` after an edit only redoes what the edit touched.

    cite extract        \\cite occurrences in the .tex files       -> citeaudit/citations.jsonl
    cite resolve        bib entries -> Semantic Scholar records     -> citeaudit/resolved.json
    cite verify         bib vs. Semantic Scholar                    -> citeaudit/bib-report.md, bib-fixes.bib
    cite fulltext       PDFs and their text                         -> citeaudit/pdfs/, citeaudit/fulltext/
    cite zotero-todo    what still has to be filed in Zotero (the agent files it with the Zotero MCP)
    cite zotero-record  record a filed item                         -> citeaudit/zotero.json
    cite judge prepare  batches for the judging agent               -> citeaudit/judge/batch-NNN.md
    cite judge merge    validate the agent's answers                -> citeaudit/judgements.json
    cite report         the audit document                          -> notes/citation-audit.md
    cite search/lookup/refs   Semantic Scholar helpers for the judging agent
    cite all, cite status

HTTP responses are cached under citeaudit/cache/ (one file per request), so re-runs are free.
"""

from __future__ import annotations

import fcntl
import glob
import hashlib
import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
from importlib import resources
from pathlib import Path

import requests
import yaml
from rapidfuzz import fuzz

from .common import (S2_API, TITLE_MATCH_THRESHOLD, Client, _field, append_jsonl, clean, log,
                     normalize_arxiv, normalize_doi, normalize_title, read_json, read_jsonl,
                     write_json, write_jsonl)

CONFIG_NAME = "citeaudit.yaml"

DEFAULTS: dict = {
    "bib": "references.bib",
    "tex": ["docs/*/abstract.tex", "docs/*/text.tex", "docs/*/appendix.tex"],
    "out": "citeaudit",
    "report": "notes/citation-audit.md",
    "zotero": {"collection": None, "data_dir": "~/Zotero"},
    "bib_verified": {},  # bib key -> how a human verified it; the entry then reports "verified"
    "s2_overrides": {},  # bib key -> S2 id / ARXIV:id / DOI:doi to pin a match, or "web" for a non-paper
    "judge": {"batch_keys": 5},
    "fulltext": {"max_chars": 150_000, "interval": 3.0},
    "user_agent": "agentic-litreview",
}

S2_PAPER_FIELDS = ("paperId,title,year,venue,publicationVenue,journal,externalIds,authors,abstract,"
                   "publicationTypes,publicationDate,openAccessPdf,citationCount")
S2_LIST_FIELDS = "paperId,title,year,venue,citationCount,authors,externalIds"

VERDICTS = ("fits", "partial", "weak", "wrong-source")
CONTRADICTION = ("none", "acknowledged", "unacknowledged")
CONFIDENCE = ("high", "medium", "low")
SEVERITY_ORDER = {"error": 0, "should-fix": 1, "cosmetic": 2}


# --------------------------------------------------------------------------- project

@dataclass
class CiteProject:
    root: Path
    cfg: dict

    @property
    def out(self) -> Path:
        return self.root / self.cfg["out"]

    @property
    def cache_dir(self) -> Path:
        return self.out / "cache"

    @property
    def judge_dir(self) -> Path:
        return self.out / "judge"

    @property
    def bib_path(self) -> Path:
        return self.root / self.cfg["bib"]

    def tex_files(self) -> list[Path]:
        files: list[Path] = []
        for pattern in self.cfg["tex"]:
            for f in sorted(glob.glob(str(self.root / pattern))):
                p = Path(f)
                if p not in files:
                    files.append(p)
        return files

    def rel(self, p: Path) -> str:
        try:
            return str(p.resolve().relative_to(self.root))
        except ValueError:
            return str(p)


def load_project(explicit: str | None = None) -> CiteProject:
    """The folder with citeaudit.yaml (searching upwards), else the current folder if it has the bib."""
    here = Path(explicit or ".").resolve()
    candidates = [here] if explicit else [here, *here.parents]
    for d in candidates:
        if (d / CONFIG_NAME).exists():
            data = yaml.safe_load((d / CONFIG_NAME).read_text()) or {}
            cfg = {**DEFAULTS, **data}
            for k in ("zotero", "judge", "fulltext"):
                cfg[k] = {**DEFAULTS[k], **(data.get(k) or {})}
            return CiteProject(root=d, cfg=cfg)
    if (here / DEFAULTS["bib"]).exists():
        return CiteProject(root=here, cfg=dict(DEFAULTS))
    raise SystemExit(f"no {CONFIG_NAME} (or references.bib) in {here} or its parents")


def load_s2_key(start: Path) -> None:
    """Take the Semantic Scholar key from the nearest `.env` in this folder or a parent.

    A key there wins over ~/.config/litreview.env. Only the key is read (S2_API_KEY or
    SEMANTIC_SCHOLAR_API[_KEY]); other variables in the file are left alone.
    """
    for d in [start, *start.parents]:
        env = d / ".env"
        if not env.is_file():
            continue
        for line in env.read_text().splitlines():
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and key.strip() in ("S2_API_KEY", "SEMANTIC_SCHOLAR_API", "SEMANTIC_SCHOLAR_API_KEY"):
                value = value.strip().strip("'\"")
                if value:
                    os.environ["S2_API_KEY"] = value
                    return


class SharedClient(Client):
    """A Client whose request spacing holds across processes (parallel judging agents share one key)."""

    def __init__(self, cache_dir: Path, min_interval: float, headers: dict | None = None, name: str = "s2"):
        super().__init__(cache_dir, 0.0, headers)
        self.spacing = min_interval
        self.lock_path = cache_dir / f".{name}.lock"

    def request(self, method, url, params=None, body=None, cache=True, allow_404=False):
        if cache and self._cache_path(method, url, params, body).exists():
            return super().request(method, url, params, body, cache, allow_404)
        with self.lock_path.open("a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            try:
                last = float(f.read().strip() or 0)
            except ValueError:
                last = 0.0
            wait = self.spacing - (time.time() - last)
            if wait > 0:
                time.sleep(wait)
            f.seek(0)
            f.truncate()
            f.write(str(time.time()))
            f.flush()
            fcntl.flock(f, fcntl.LOCK_UN)
        return super().request(method, url, params, body, cache, allow_404)


def s2(project: CiteProject) -> SharedClient:
    key = os.environ.get("S2_API_KEY")
    c = SharedClient(project.cache_dir / "s2", 1.1 if key else 1.5, headers={"x-api-key": key} if key else None)
    c.max_attempts = int(os.environ.get("LITREVIEW_S2_ATTEMPTS", 7))
    return c


def dblp(project: CiteProject) -> SharedClient:
    c = SharedClient(project.cache_dir / "dblp", 1.0, headers={"User-Agent": project.cfg["user_agent"]}, name="dblp")
    c.max_attempts = 3
    return c


def cached_text(project: CiteProject, url: str, sub: str) -> tuple[int, str]:
    """GET a non-JSON resource with an on-disk cache: (status, text)."""
    d = project.cache_dir / sub
    d.mkdir(parents=True, exist_ok=True)
    path = d / (hashlib.sha1(url.encode()).hexdigest() + ".json")
    if path.exists():
        data = json.loads(path.read_text())
        return data["status"], data["text"]
    try:
        r = requests.get(url, timeout=60, headers={"User-Agent": project.cfg["user_agent"]}, allow_redirects=True)
        status, text = r.status_code, (r.text if r.status_code == 200 else "")
    except requests.RequestException as e:
        status, text = 0, str(e)
    if status != 0:  # do not cache network errors
        path.write_text(json.dumps({"status": status, "text": text}))
    return status, text


def sha(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


# --------------------------------------------------------------------------- BibTeX

_ENTRY = re.compile(r"^@(\w+)\s*\{\s*([^,\s]+)\s*,", re.MULTILINE)
BIB_FIELDS = ("title", "author", "year", "journal", "booktitle", "doi", "url", "eprint", "archiveprefix",
              "howpublished", "note", "volume", "pages", "publisher", "series", "number")


def read_bib_full(path: Path) -> dict[str, dict]:
    """{key: {type, raw, hash, fields..., arxiv, doi}} for every entry of a BibTeX file."""
    text = path.read_text()
    starts = [m for m in _ENTRY.finditer(text) if m.group(1).lower() not in ("comment", "string", "preamble")]
    out = {}
    for k, m in enumerate(starts):
        end = starts[k + 1].start() if k + 1 < len(starts) else len(text)
        raw = text[m.start():end]
        # drop trailing comment lines that belong to the next entry's header
        raw = re.sub(r"(\n\s*%[^\n]*)+\s*$", "", raw.rstrip()).rstrip() + "\n"
        body = raw[m.end() - m.start():]
        e = {f: _field(body, f) for f in BIB_FIELDS}
        idtext = " ".join(x for x in (e["url"], e["eprint"], e["journal"], e["volume"], e["note"]) if x)
        e.update({
            "type": m.group(1).lower(),
            "key": m.group(2),
            "raw": raw,
            "hash": sha(re.sub(r"\s+", " ", raw)),
            "doi": normalize_doi(e["doi"]),
            "arxiv": normalize_arxiv(idtext) if re.search(r"arxiv|^\s*\d{4}\.\d{4,5}", idtext, re.I) else None,
        })
        if not e["url"]:
            m2 = re.search(r"\\url\{([^}]+)\}", (e["howpublished"] or "") + " " + (e["note"] or ""))
            e["url"] = m2.group(1) if m2 else None
        if not e["arxiv"] and e["doi"] and e["doi"].startswith("10.48550/arxiv."):
            e["arxiv"] = normalize_arxiv(e["doi"])
        out[m.group(2)] = e
    return out


_ACCENT = re.compile(r"\\[\'\"`^~=.uvHckrbd]\s*\{?\s*([A-Za-z])\}?")
_SPECIAL = {r"\o": "o", r"\O": "O", r"\ss": "ss", r"\l": "l", r"\L": "L", r"\aa": "a", r"\AA": "A",
            r"\ae": "ae", r"\i": "i", r"\&": "&"}


def delatex(s: str | None) -> str:
    if not s:
        return ""
    s = _ACCENT.sub(r"\1", s)
    for k, v in _SPECIAL.items():
        s = re.sub(re.escape(k) + r"(?![A-Za-z])", v, s)
    s = re.sub(r"\\[A-Za-z]+\*?", " ", s)
    s = s.replace("{", "").replace("}", "").replace("~", " ")
    return re.sub(r"\s+", " ", s).strip()


def ascii_fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def surname(name: str, bib: bool) -> str:
    name = ascii_fold(delatex(name) if bib else name).strip()
    if bib and "," in name:
        last = name.split(",")[0]
    else:
        parts = [p for p in name.split() if not re.fullmatch(r"(jr|sr|ii|iii)\.?", p.lower())]
        last = parts[-1] if parts else name
    return re.sub(r"[^a-z]", "", last.lower())


def same_surname(a: str, b: str) -> bool:
    """Equal, or equal up to a particle or a second surname ("vanhasselt" ~ "hasselt")."""
    return a == b or (min(len(a), len(b)) >= 3 and (a.endswith(b) or b.endswith(a)))


def bib_authors(author: str | None) -> tuple[list[str], bool]:
    """(surnames, truncated) from a BibTeX author field."""
    if not author:
        return [], False
    names = [n.strip() for n in re.split(r"\s+and\s+", author) if n.strip()]
    truncated = bool(names) and names[-1].lower() in ("others", "{others}")
    if truncated:
        names = names[:-1]
    return [surname(n, bib=True) for n in names], truncated


def is_web(e: dict) -> bool:
    """A software/documentation entry: @misc/@online/@software without a paper identifier."""
    return e["type"] in ("misc", "online", "software", "manual") and not e["arxiv"] and not e["doi"]


# --------------------------------------------------------------------------- 1. extract

_CITE = re.compile(r"\\(?![Nn]ocite)([A-Za-z]*cite[A-Za-z]*)\*?\s*(?:\[[^\]]*\]\s*){0,2}\{([^}]+)\}")
_SECTION = re.compile(r"\\(section|subsection|subsubsection|paragraph)\*?\s*\{((?:[^{}]|\{[^{}]*\})*)\}")
_ABBREV = re.compile(r"(?:\b(?:e\.g|i\.e|et al|cf|vs|Fig|Figs|Sec|Secs|Eq|Tab|resp|approx|incl|w\.r\.t|"
                     r"etc|no|No|Ch|App|[A-Z])\.)$")


def strip_comments(text: str) -> str:
    return "\n".join(re.sub(r"(?<!\\)%.*$", "", line) for line in text.split("\n"))


def boundaries(text: str) -> list[int]:
    """Offsets where a sentence (or a paragraph, item, heading, environment) starts."""
    b = {0, len(text)}
    for m in re.finditer(r"\n\s*\n|\\item\b|\\(?:sub)*section\*?\{|\\paragraph\*?\{|\\(?:begin|end)\{[^}]*\}|"
                         r"\\caption\{", text):
        b.add(m.start())
        if m.group(0).startswith(("\n", "\\end")):
            b.add(m.end())
    for m in re.finditer(r"\\begin\{[^}]*\}(?:\s*(?:\[[^\]]*\]|\{(?:[^{}]|\{[^{}]*\})*\}))*", text):
        b.add(m.end())  # environment arguments (column specs) are not part of the first row
    for m in _SECTION.finditer(text):  # a heading (and its label) is not part of the next sentence
        lbl = re.match(r"\s*\\label\{[^}]*\}", text[m.end():])
        b.add(m.start())
        b.add(m.end() + (lbl.end() if lbl else 0))
    for m in re.finditer(r"\\\\(?:\[[^\]]*\])?", text):  # table rows / forced line breaks
        b.add(m.end())
    for m in re.finditer(r"[.!?](?:''|\))?\s+(?=[A-Z\\(`])", text):
        if not _ABBREV.search(text[max(0, m.start() - 12):m.start() + 1]):
            b.add(m.end())
    return sorted(b)


def flat(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def section_title(raw: str) -> str:
    return flat(delatex(re.sub(r"\\label\{[^}]*\}", "", raw)))


def extract(project: CiteProject) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    for path in project.tex_files():
        text = strip_comments(path.read_text())
        bounds = boundaries(text)
        segs = [flat(text[a:b]) for a, b in zip(bounds, bounds[1:])]
        heads = [(m.start(), m.group(1), section_title(m.group(2))) for m in _SECTION.finditer(text)]
        default = {"abstract.tex": "Abstract", "appendix.tex": "Appendix"}.get(path.name, "")
        for m in _CITE.finditer(text):
            o = m.start()
            i = max(k for k, b in enumerate(bounds) if b <= o)
            sentence, prev, nxt = segs[i], "", ""
            for k in range(i - 1, -1, -1):
                if segs[k]:
                    prev = segs[k]
                    break
            for k in range(i + 1, len(segs)):
                if segs[k]:
                    nxt = segs[k]
                    break
            sec = sub = para = ""
            for start, level, title in heads:
                if start > o:
                    break
                if level == "section":
                    sec, sub, para = title, "", ""
                elif level == "subsection":
                    sub, para = title, ""
                elif level != "subsubsection":
                    para = title
            if default == "Appendix" and sec:
                sec = f"Appendix: {sec}"
            line = text.count("\n", 0, o) + 1
            for key in [k.strip() for k in m.group(2).split(",") if k.strip()]:
                cid = sha(key + "|" + sentence)
                if cid in seen:
                    continue
                seen.add(cid)
                rows.append({"cid": cid, "key": key, "file": project.rel(path), "line": line,
                             "command": m.group(1), "section": sec or default, "subsection": sub,
                             "paragraph": para, "sentence": sentence[:1500], "prev": prev[-600:],
                             "next": nxt[:600]})
    write_jsonl(project.out / "citations.jsonl", rows)
    bib = read_bib_full(project.bib_path)
    cited = {r["key"] for r in rows}
    summary = {"occurrences": len(rows), "cited_keys": len(cited),
               "missing_in_bib": sorted(cited - set(bib)), "uncited_in_bib": sorted(set(bib) - cited)}
    write_json(project.out / "keys.json", summary)
    log(f"extract: {len(rows)} citation occurrences of {len(cited)} keys in {len(project.tex_files())} files; "
        f"{len(summary['missing_in_bib'])} missing in bib, {len(summary['uncited_in_bib'])} bib entries uncited")
    return rows


# --------------------------------------------------------------------------- 2. resolve

def trim_s2(p: dict) -> dict:
    keep = ("paperId", "title", "year", "venue", "publicationVenue", "journal", "externalIds", "authors",
            "abstract", "publicationTypes", "publicationDate", "openAccessPdf", "citationCount")
    out = {k: p.get(k) for k in keep}
    out["authors"] = [a.get("name") for a in p.get("authors") or []]
    pv = p.get("publicationVenue") or {}
    out["publicationVenue"] = {k: pv.get(k) for k in ("name", "type", "alternate_names")} if pv else None
    return out


def register_papers(project: CiteProject, papers: list[dict]) -> None:
    """Remember S2 ids the agent has seen, so `judge merge` can reject invented alternatives."""
    for p in papers:
        if p and p.get("paperId"):
            append_jsonl(project.out / "known_papers.jsonl",
                         {"paperId": p["paperId"], "title": p.get("title"), "year": p.get("year")})


def resolve(project: CiteProject) -> dict:
    bib = read_bib_full(project.bib_path)
    client = s2(project)
    previous = read_json(project.out / "resolved.json")
    out: dict = {}
    todo: dict[str, dict] = {}
    for key, e in bib.items():
        old = previous.get(key) or {}
        if old.get("hash") == e["hash"] and old.get("status") in ("resolved", "web-ok"):
            out[key] = old  # unchanged entry, already resolved
        else:
            todo[key] = e

    # 1. identifiers, in one batch request (S2 throttles single lookups hard)
    overrides = project.cfg.get("s2_overrides") or {}
    by_id: dict[str, str] = {}
    for key, e in todo.items():
        if overrides.get(key) and overrides[key] != "web":
            by_id[overrides[key]] = key
        elif e["arxiv"]:
            by_id[f"ARXIV:{e['arxiv']}"] = key
        elif e["doi"]:
            by_id[f"DOI:{e['doi']}"] = key
    found: dict[str, tuple[dict, str]] = {}
    ids = sorted(by_id)
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        try:
            papers = client.request("POST", f"{S2_API}/paper/batch", params={"fields": S2_PAPER_FIELDS},
                                    body={"ids": chunk})
        except RuntimeError as ex:  # HTTP 400 when no id in the chunk is known
            if "HTTP 400" not in str(ex):
                raise
            papers = [None] * len(chunk)
        for pid, p in zip(chunk, papers):
            if p:
                found[by_id[pid]] = (p, pid.split(":")[0].lower())

    # 2. title match for the rest
    for n, (key, e) in enumerate(todo.items(), 1):
        rec: dict = {"hash": e["hash"], "kind": "web" if is_web(e) or overrides.get(key) == "web" else "paper"}
        paper, how = found.get(key, (None, None))
        if paper and overrides.get(key):
            how = "override"
        title = delatex(e["title"])
        failed = False
        if not paper and title and rec["kind"] == "paper":
            try:
                data = client.request("GET", f"{S2_API}/paper/search/match",
                                      params={"query": normalize_title(title), "fields": S2_PAPER_FIELDS},
                                      allow_404=True)
            except RuntimeError as ex:  # throttled for too long: retry on the next run
                log(f"  {key}: {ex}"[:200])
                data, failed = None, True
            p = ((data or {}).get("data") or [None])[0]
            if p and fuzz.ratio(normalize_title(p.get("title")), normalize_title(title)) >= TITLE_MATCH_THRESHOLD:
                paper, how = p, "title-match"
            elif not failed:  # /search/match misses some titles (colons, acronyms): try relevance search
                try:
                    data = client.request("GET", f"{S2_API}/paper/search",
                                          params={"query": normalize_title(title), "fields": S2_PAPER_FIELDS,
                                                  "limit": 5}, allow_404=True)
                except RuntimeError:
                    data, failed = None, True
                for q in (data or {}).get("data") or []:
                    if fuzz.ratio(normalize_title(q.get("title")), normalize_title(title)) >= TITLE_MATCH_THRESHOLD:
                        paper, how = q, "title-search"
                        break
        if failed:
            rec.update({"status": "retry"})
        elif paper:
            rec.update({"status": "resolved", "resolved_by": how, "s2": trim_s2(paper)})
        elif rec["kind"] == "web":
            status, _ = cached_text(project, e["url"], "web") if e["url"] else (None, "")
            rec.update({"status": "web-ok" if status == 200 else ("web-no-url" if not e["url"] else "web-broken"),
                        "url_status": status})
        else:
            rec.update({"status": "unresolved"})
        out[key] = rec
        if n % 10 == 0:
            log(f"  resolved {n}/{len(todo)}")
            write_json(project.out / "resolved.json", {**previous, **out})
    out = {k: out[k] for k in bib}
    write_json(project.out / "resolved.json", out)
    register_papers(project, [r["s2"] for r in out.values() if r.get("s2")])
    counts: dict[str, int] = {}
    for r in out.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    log(f"resolve: {counts}")
    return out


# --------------------------------------------------------------------------- 3. verify

PREPRINT = re.compile(r"arxiv|corr|preprint|biorxiv|openreview", re.I)


def s2_venue(p: dict) -> str:
    pv = (p.get("publicationVenue") or {}).get("name") or ""
    return pv or p.get("venue") or ((p.get("journal") or {}).get("name") or "")


def compare(e: dict, p: dict) -> list[dict]:
    """Findings for one bib entry against its Semantic Scholar record."""
    f: list[dict] = []

    def add(sev: str, field: str, msg: str) -> None:
        f.append({"severity": sev, "field": field, "message": msg})

    bt, st = normalize_title(delatex(e["title"])), normalize_title(p.get("title"))
    if bt != st:
        r = fuzz.ratio(bt, st)
        contained = bool(bt and st) and (bt in st or st in bt)  # subtitle or acronym prefix dropped
        add("cosmetic" if r >= TITLE_MATCH_THRESHOLD or contained else "error", "title",
            f"bib “{delatex(e['title'])}” vs. S2 “{p.get('title')}” (similarity {r:.0f})")

    ours, truncated = bib_authors(e["author"])
    theirs = [surname(a, bib=False) for a in p.get("authors") or []]
    # S2 sometimes stores a double surname as given name + surname ("Anoop Korattikara Balan"):
    # where our surname is another part of S2's full name, use ours
    full = [{re.sub(r"[^a-z]", "", t.lower()) for t in ascii_fold(a).split()} for a in p.get("authors") or []]
    theirs = [next((o for o in ours if o and o in full[i]), t) for i, t in enumerate(theirs)]
    permuted = (ours and len(ours) == len(theirs) and not truncated
                and all(any(same_surname(a, b) for b in theirs) for a in ours)
                and not all(same_surname(a, b) for a, b in zip(ours, theirs)))
    if permuted:
        moved = [f"#{i + 1} {a}" for i, (a, b) in enumerate(zip(ours, theirs)) if not same_surname(a, b)]
        add("should-fix", "author", "same authors, different order (" + ", ".join(moved[:4]) + "); S2 often keeps "
            "the arXiv order, so check the venue PDF")
    elif ours and theirs:
        if not same_surname(ours[0], theirs[0]):
            add("error", "author", f"first author: bib {ours[0]!r}, S2 {theirs[0]!r}")
        if truncated:
            if len(theirs) <= len(ours):
                add("cosmetic", "author", "bib ends with 'and others' but S2 lists no further authors")
        elif len(ours) != len(theirs):
            add("should-fix", "author", f"bib has {len(ours)} authors, S2 has {len(theirs)}")
        else:
            diff = [(i + 1, a, b) for i, (a, b) in enumerate(zip(ours, theirs)) if not same_surname(a, b)]
            if diff:
                add("should-fix" if len(diff) > 1 else "cosmetic", "author",
                    "surname differs at " + ", ".join(f"#{i} (bib {a!r}, S2 {b!r})" for i, a, b in diff[:5]))
    elif not ours:
        add("should-fix", "author", "bib entry has no authors")

    venue = s2_venue(p)
    bib_venue = delatex(e["booktitle"] or e["journal"] or e["howpublished"] or "")
    bib_is_preprint = (not bib_venue or bool(PREPRINT.search(bib_venue))) and e["type"] in ("article", "misc", "unpublished")
    s2_published = bool(venue) and not PREPRINT.search(venue)
    if bib_is_preprint and s2_published:
        add("should-fix", "venue", f"cited as a preprint, but S2 lists it at {venue} ({p.get('year')})")
    elif bib_venue and venue and not bib_is_preprint and not PREPRINT.search(venue):
        a, b = normalize_title(bib_venue), normalize_title(venue)
        alts = [normalize_title(x) for x in ((p.get("publicationVenue") or {}).get("alternate_names") or [])]
        if fuzz.token_set_ratio(a, b) < 60 and not any(fuzz.token_set_ratio(a, x) >= 80 for x in alts):
            add("cosmetic", "venue", f"bib “{bib_venue}”, S2 “{venue}” (check)")

    year = int(e["year"]) if e["year"] and str(e["year"]).isdigit() else None
    if year and p.get("year") and year != p["year"]:
        # S2's year is usually the first (preprint) appearance; a venue year one later is normal
        sev = "cosmetic" if (bib_is_preprint and not s2_published) or year == p["year"] + 1 else "should-fix"
        add(sev, "year", f"bib {year}, S2 {p['year']}" + (" (S2 gives the preprint year)" if year == p["year"] + 1 else ""))
    elif not year:
        add("should-fix", "year", "bib entry has no year")

    s2doi = normalize_doi((p.get("externalIds") or {}).get("DOI"))
    if s2doi and not s2doi.startswith("10.48550") and not e["doi"]:
        add("cosmetic", "doi", f"S2 has DOI {s2doi}")
    elif s2doi and e["doi"] and s2doi != e["doi"] and not e["doi"].startswith("10.48550") \
            and not s2doi.startswith("10.48550"):
        add("should-fix", "doi", f"bib DOI {e['doi']}, S2 DOI {s2doi}")
    return sorted(f, key=lambda x: SEVERITY_ORDER[x["severity"]])


def dblp_bibtex(project: CiteProject, title: str, key: str) -> tuple[str | None, str | None]:
    """(BibTeX with our key, DBLP key) of the best DBLP match for a title; prefers non-CoRR records."""
    try:
        data = dblp(project).request("GET", "https://dblp.org/search/publ/api",
                                     params={"q": normalize_title(title), "format": "json", "h": 10}, allow_404=True)
    except (RuntimeError, ValueError) as ex:  # DBLP answers 202/empty when it throttles
        log(f"  DBLP unavailable for {key}: {ex}"[:160])
        return None, None
    hits = (((data or {}).get("result") or {}).get("hits") or {}).get("hit") or []
    best = None
    for h in hits:
        info = h.get("info") or {}
        r = fuzz.ratio(normalize_title(delatex(info.get("title", ""))), normalize_title(title))
        if r < TITLE_MATCH_THRESHOLD:
            continue
        informal = info.get("type", "").startswith("Informal")
        rank = (0 if not informal else 1, -r)
        if best is None or rank < best[0]:
            best = (rank, info.get("key"))
    if not best or not best[1]:
        return None, None
    status, text = cached_text(project, f"https://dblp.org/rec/{best[1]}.bib?param=1", "dblp-bib")
    if status != 200 or not text.strip().startswith("@"):
        return None, best[1]
    text = re.sub(r"^(@\w+\s*\{)\s*[^,]+,", rf"\g<1>{key},", text.strip(), count=1)
    return text + "\n", best[1]


def s2_bibtex(key: str, p: dict, e: dict) -> str:
    """A BibTeX entry built from a Semantic Scholar record, keeping our key and unknown-to-S2 fields."""
    types = p.get("publicationTypes") or []
    venue = s2_venue(p)
    ext = p.get("externalIds") or {}
    published = venue and not PREPRINT.search(venue)
    kind = ("inproceedings" if published and ("Conference" in types or (p.get("publicationVenue") or {}).get("type") == "conference")
            else "article" if published else "misc")
    # S2 abbreviates given names ("A. Srinivas"); keep our author list unless we have none
    authors = e.get("author") or " and ".join(p.get("authors") or [])
    f = {"title": "{" + (p.get("title") or "") + "}", "author": "{" + authors + "}"}
    if kind == "inproceedings":
        f["booktitle"] = "{" + venue + "}"
    elif kind == "article":
        f["journal"] = "{" + venue + "}"
    year = e["year"] if e["year"] and published and abs(int(e["year"]) - (p.get("year") or 0)) <= 1 else p.get("year")
    f["year"] = "{" + str(year) + "}"
    doi = normalize_doi(ext.get("DOI"))
    if doi and not doi.startswith("10.48550"):
        f["doi"] = "{" + doi + "}"
    if ext.get("ArXiv"):
        f["eprint"] = "{" + ext["ArXiv"] + "}"
        f["archiveprefix"] = "{arXiv}"
    if e.get("url"):
        f["url"] = "{" + e["url"] + "}"
    body = ",\n".join(f"  {k:<13}= {v}" for k, v in f.items())
    return f"@{kind}{{{key},\n{body}\n}}\n"


def verify(project: CiteProject) -> dict:
    bib = read_bib_full(project.bib_path)
    resolved = read_json(project.out / "resolved.json")
    keys = read_json(project.out / "keys.json")
    cited = set(bib) - set(keys.get("uncited_in_bib", []))
    report: dict = {}
    for key, e in bib.items():
        r = resolved.get(key) or {}
        if r.get("hash") != e["hash"]:
            report[key] = {"status": "stale", "findings": [{"severity": "should-fix", "field": "-",
                           "message": "entry changed since `cite resolve`; rerun it"}]}
        elif r.get("status") == "resolved":
            fs = compare(e, r["s2"])
            worst = fs[0]["severity"] if fs else "ok"
            report[key] = {"status": worst, "findings": fs}
        elif r.get("status", "").startswith("web"):
            ok = r["status"] == "web-ok"
            report[key] = {"status": "ok" if ok else "should-fix", "findings": [] if ok else [
                {"severity": "should-fix", "field": "url", "message": f"URL check: {r['status']} ({r.get('url_status')})"}]}
        else:
            report[key] = {"status": "unresolved", "findings": [
                {"severity": "should-fix", "field": "-", "message": "not found on Semantic Scholar; verify by hand (DBLP / publisher)"}]}
        note = (project.cfg.get("bib_verified") or {}).get(key)
        if note and report[key]["status"] not in ("ok", "stale"):
            for f in report[key]["findings"]:
                f["severity"] = "cosmetic"
            report[key]["findings"].append({"severity": "cosmetic", "field": "verified", "message": str(note)})
            report[key]["status"] = "verified"
        report[key]["cited"] = key in cited

    fixes = ["% Proposed corrections from `litreview cite verify` — review before copying into references.bib.",
             f"% Generated {date.today().isoformat()}. Source per entry: DBLP when it has the paper, else Semantic Scholar.", ""]
    for key, rep in report.items():
        if rep["status"] not in ("error", "should-fix", "unresolved"):
            continue
        e, r = bib[key], resolved.get(key) or {}
        if r.get("kind") == "web":
            continue
        title = (r.get("s2") or {}).get("title") or delatex(e["title"])
        why = "; ".join(f"{f['field']}: {f['message']}" for f in rep["findings"] if f["severity"] != "cosmetic")
        if any(f["field"] == "author" for f in rep["findings"]):
            why += " — S2 often keeps the arXiv author order; check the venue PDF before changing it"
        if all(f["field"] in ("author", "-") for f in rep["findings"] if f["severity"] != "cosmetic") \
                and r.get("status") == "resolved":
            rep["fix_source"] = None
            fixes += [f"% {key}: {why}", "% no replacement proposed: confirm the author order by hand", ""]
            continue
        text, dkey = dblp_bibtex(project, title, key)
        if text:
            rep["fix_source"] = f"dblp:{dkey}"
            fixes += [f"% {key}: {why}", f"% source: https://dblp.org/rec/{dkey}", text]
        elif r.get("s2"):
            rep["fix_source"] = "s2"
            fixes += [f"% {key}: {why}", f"% source: Semantic Scholar {r['s2']['paperId']} (DBLP unavailable)",
                      s2_bibtex(key, r["s2"], e)]
        else:
            rep["fix_source"] = None
            fixes += [f"% {key}: {why}", "% no DBLP or S2 record; check by hand", ""]
    (project.out / "bib-fixes.bib").write_text("\n".join(fixes))
    write_json(project.out / "bib-check.json", report)
    write_bib_report(project, bib, resolved, report)
    counts: dict[str, int] = {}
    for v in report.values():
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    log(f"verify: {counts} -> {project.rel(project.out / 'bib-report.md')}, {project.rel(project.out / 'bib-fixes.bib')}")
    return report


def write_bib_report(project, bib, resolved, report) -> None:
    order = {"error": 0, "should-fix": 1, "unresolved": 2, "stale": 3, "cosmetic": 4, "verified": 5, "ok": 6}
    lines = [f"# Bibliography check against Semantic Scholar", "",
             f"Generated by `litreview cite verify` on {date.today().isoformat()} from `{project.cfg['bib']}`. "
             "Do not edit; rerun.", "",
             "| status | entries |", "|---|---|"]
    counts: dict[str, int] = {}
    for v in report.values():
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    lines += [f"| {k} | {counts[k]} |" for k in sorted(counts, key=lambda k: order.get(k, 9))]
    lines += ["", "Proposed replacements for the `error`, `should-fix` and `unresolved` entries are in "
              "`bib-fixes.bib`.", ""]
    for key in sorted(report, key=lambda k: (order.get(report[k]["status"], 9), k)):
        rep, r = report[key], resolved.get(key) or {}
        if rep["status"] == "ok":
            continue
        p = r.get("s2") or {}
        link = f"https://www.semanticscholar.org/paper/{p['paperId']}" if p.get("paperId") else ""
        lines.append(f"## `{key}` — {rep['status']}{'' if rep['cited'] else ' (not cited)'}")
        lines.append("")
        lines.append(f"- bib: {delatex(bib[key]['title'])} ({bib[key]['year']})")
        if p:
            lines.append(f"- S2: [{p.get('title')}]({link}), {s2_venue(p) or 'no venue'} {p.get('year') or ''} "
                         f"(matched by {r.get('resolved_by')})")
        for f in rep["findings"]:
            lines.append(f"- **{f['severity']}** · {f['field']}: {f['message']}")
        lines.append("")
    ok = sorted(k for k, v in report.items() if v["status"] == "ok")
    lines += [f"## OK ({len(ok)})", "", ", ".join(f"`{k}`" for k in ok), ""]
    (project.out / "bib-report.md").write_text("\n".join(lines))


# --------------------------------------------------------------------------- 4. fulltext

def zotero_pdfs(project: CiteProject) -> dict[str, Path]:
    """{Zotero item key: local PDF path} from the Zotero data folder, read-only (no lock taken)."""
    import sqlite3

    data = Path(os.path.expanduser(project.cfg["zotero"].get("data_dir") or "~/Zotero"))
    db = data / "zotero.sqlite"
    if not db.exists():
        return {}
    con = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
    rows = con.execute("""select p.key, c.key, a.path from itemAttachments a join items c on c.itemID = a.itemID
                          join items p on p.itemID = a.parentItemID where a.contentType = 'application/pdf'""")
    out = {}
    for parent, child, path in rows:
        if path and path.startswith("storage:"):
            f = data / "storage" / child / path[len("storage:"):]
            if f.exists() and parent not in out:
                out[parent] = f
    con.close()
    return out


def fulltext(project: CiteProject, limit: int | None = None) -> dict:
    from .fulltext import extract_text

    bib = read_bib_full(project.bib_path)
    resolved = read_json(project.out / "resolved.json")
    pdf_dir, txt_dir = project.out / "pdfs", project.out / "fulltext"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    txt_dir.mkdir(parents=True, exist_ok=True)
    index_path = project.out / "fulltext.json"
    index = read_json(index_path)
    session = requests.Session()
    session.headers["User-Agent"] = project.cfg["user_agent"]
    interval, max_chars = float(project.cfg["fulltext"]["interval"]), int(project.cfg["fulltext"]["max_chars"])
    downloaded, last = 0, 0.0
    zot = read_json(project.out / "zotero.json")
    local = zotero_pdfs(project)
    for key, e in bib.items():
        r = resolved.get(key) or {}
        zitem = (zot.get(key) or {}).get("item")
        pdf_path = project.out / "pdfs" / f"{key}.pdf"
        if not pdf_path.exists() and zitem in local and (index.get(key) or {}).get("status") != "ok":
            pdf_path.parent.mkdir(parents=True, exist_ok=True)
            pdf_path.write_bytes(local[zitem].read_bytes())
            index[key] = {"source": "zotero"}
        if r.get("kind") == "web":
            index[key] = {"source": None, "status": "web"}
            continue
        txt, pdf = txt_dir / f"{key}.txt", pdf_dir / f"{key}.pdf"
        if txt.exists() and (index.get(key) or {}).get("status") == "ok":
            continue
        p = r.get("s2") or {}
        pinned = str((project.cfg.get("s2_overrides") or {}).get(key) or "")
        arxiv = (e["arxiv"] or normalize_arxiv((p.get("externalIds") or {}).get("ArXiv"))
                 or (normalize_arxiv(pinned) if pinned.upper().startswith("ARXIV:") else None))
        urls = []
        if arxiv:
            urls.append((f"https://arxiv.org/pdf/{arxiv}", "arxiv"))
        oa = (p.get("openAccessPdf") or {}).get("url")
        if oa:
            urls.append((oa, "open-access"))
        if e["url"] and e["url"].lower().endswith(".pdf"):
            urls.append((e["url"], "bib-url"))
        if not pdf.exists():
            if not urls:
                index[key] = {"source": None, "status": "no-pdf"}
                continue
            if limit and downloaded >= limit:
                break
            status = "download failed"
            for url, source in urls:
                time.sleep(max(0.0, interval - (time.monotonic() - last)))
                last = time.monotonic()
                try:
                    resp = session.get(url, timeout=120)
                except requests.RequestException as ex:
                    log(f"  {key}: {ex}")
                    continue
                if resp.status_code == 200 and resp.content[:4] == b"%PDF":
                    pdf.write_bytes(resp.content)
                    downloaded += 1
                    index[key] = {"source": source, "url": url}
                    break
                status = f"download failed ({resp.status_code})"
            if not pdf.exists():
                index[key] = {"source": None, "status": status}
                continue
        try:
            text = extract_text(pdf, max_chars)
            txt.write_text(text, errors="replace")
            index[key] = {**(index.get(key) or {}), "status": "ok", "sha": sha(text)}
        except Exception as ex:  # pypdf raises many kinds of errors on broken PDFs
            index[key] = {**(index.get(key) or {}), "status": f"parse failed ({type(ex).__name__})"}
        if downloaded and downloaded % 20 == 0:
            write_json(index_path, index)
            log(f"  {downloaded} PDFs downloaded")
    write_json(index_path, index)
    counts: dict[str, int] = {}
    for v in index.values():
        s = v["status"].split(" (")[0]
        counts[s] = counts.get(s, 0) + 1
    log(f"fulltext: {counts}")
    return index


# --------------------------------------------------------------------------- 5. Zotero

def zotero_todo(project: CiteProject) -> list[dict]:
    """Entries not yet in citeaudit/zotero.json, with the identifier the Zotero MCP should use."""
    bib = read_bib_full(project.bib_path)
    resolved = read_json(project.out / "resolved.json")
    done = read_json(project.out / "zotero.json")
    ft = read_json(project.out / "fulltext.json")
    todo = []
    for key, e in bib.items():
        if key in done and done[key].get("hash") == e["hash"]:
            continue
        p = (resolved.get(key) or {}).get("s2") or {}
        doi = e["doi"] or normalize_doi((p.get("externalIds") or {}).get("DOI"))
        arxiv = e["arxiv"] or normalize_arxiv((p.get("externalIds") or {}).get("ArXiv"))
        if doi and not doi.startswith("10.48550"):
            source, stype = doi, "doi"
        elif arxiv:
            source, stype = f"https://arxiv.org/abs/{arxiv}", "url"
        else:
            source, stype = e["raw"], "bibtex"
        pdf = project.out / "pdfs" / f"{key}.pdf"
        todo.append({"key": key, "hash": e["hash"], "title": delatex(e["title"]), "source": source,
                     "source_type": stype, "pdf": str(pdf) if pdf.exists() and (ft.get(key) or {}).get("status") == "ok" else None})
    return todo


def zotero_record(project: CiteProject, key: str, item: str, pdf: str) -> None:
    bib = read_bib_full(project.bib_path)
    if key not in bib:
        raise SystemExit(f"{key} is not in {project.cfg['bib']}")
    path = project.out / "zotero.json"
    # read-modify-write under a lock: several agents may record at once
    with (project.out / ".zotero.lock").open("a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        data = read_json(path)
        data[key] = {"item": item, "pdf": pdf, "hash": bib[key]["hash"], "collection": project.cfg["zotero"]["collection"]}
        write_json(path, dict(sorted(data.items())))
        fcntl.flock(f, fcntl.LOCK_UN)


# --------------------------------------------------------------------------- 6./7. judging

def current_sha(ft: dict, key: str) -> str:
    v = ft.get(key) or {}
    return v.get("sha", "") if v.get("status") == "ok" else ""


def pending(project: CiteProject) -> list[dict]:
    cits = read_jsonl(project.out / "citations.jsonl")
    judged = read_json(project.out / "judgements.json")
    ft = read_json(project.out / "fulltext.json")
    return [c for c in cits if (judged.get(c["cid"]) or {}).get("fulltext_sha", None) != current_sha(ft, c["key"])
            or c["cid"] not in judged]


def batch_files(project: CiteProject) -> list[Path]:
    return sorted(project.judge_dir.glob("batch-*.md"))


def judge_prepare(project: CiteProject, size: int | None = None, limit: int | None = None) -> list[Path]:
    project.judge_dir.mkdir(parents=True, exist_ok=True)
    # Unanswered batches are rewritten from scratch, so a changed sentence never leaves a stale batch.
    for b in batch_files(project):
        if not (project.judge_dir / b.name.replace("batch-", "decisions-").replace(".md", ".json")).exists():
            b.unlink()
    taken = set()
    for d in project.judge_dir.glob("decisions-*.json"):
        try:
            taken |= {x.get("cid") for x in json.loads(d.read_text())}
        except (json.JSONDecodeError, AttributeError):
            pass
    todo = [c for c in pending(project) if c["cid"] not in taken]
    by_key: dict[str, list[dict]] = {}
    for c in todo:
        by_key.setdefault(c["key"], []).append(c)
    keys = list(by_key)
    if limit:
        keys = keys[:limit]
    size = size or int(project.cfg["judge"]["batch_keys"])
    bib = read_bib_full(project.bib_path)
    resolved = read_json(project.out / "resolved.json")
    ft = read_json(project.out / "fulltext.json")
    nums = [int(re.search(r"(\d+)", p.name).group(1)) for p in project.judge_dir.glob("*-*.*")
            if re.search(r"(\d+)", p.name)]
    nums += [int(re.search(r"(\d+)", p.name).group(1)) for p in (project.judge_dir / "merged").glob("*")
             if re.search(r"(\d+)", p.name)] if (project.judge_dir / "merged").exists() else []
    n = max(nums, default=0)
    tex = ", ".join(f"`{project.root / project.rel(p)}`" for p in project.tex_files())
    written = []
    for i in range(0, len(keys), size):
        n += 1
        lines = [f"# Citation-judging batch {n:03d}", "",
                 f"Read `{project.judge_dir / 'INSTRUCTIONS.md'}` first. The paper under audit: {tex}.",
                 f"Write your answers to `{project.judge_dir / f'decisions-{n:03d}.json'}`.", ""]
        for key in keys[i:i + size]:
            e, r = bib.get(key), resolved.get(key) or {}
            p = r.get("s2") or {}
            lines += [f"## `{key}`", ""]
            if not e:
                lines += ["**Not in the bibliography.** Judge from the sentence only; verdict `wrong-source`, "
                          "confidence low, and say so.", ""]
            else:
                lines += ["```bibtex", e["raw"].strip(), "```", ""]
            if p:
                lines += [f"- Semantic Scholar: `{p['paperId']}` — {p.get('title')} — {s2_venue(p) or 'no venue'} "
                          f"{p.get('year') or ''}, {p.get('citationCount')} citations",
                          f"- Abstract: {clean(p.get('abstract')) or '(none)'}"]
            elif r.get("kind") == "web":
                lines.append(f"- Software / documentation entry; URL check: {r.get('status')}. Judge whether a web "
                             "reference is the right kind of source for the sentence (or a paper should be cited).")
            else:
                lines.append("- Not found on Semantic Scholar.")
            t = project.out / "fulltext" / f"{key}.txt"
            if current_sha(ft, key):
                lines.append(f"- Full text: `{t}`")
            else:
                lines.append("- Full text: none (judge from the abstract; confidence at most medium)")
            lines += ["", "Occurrences:", ""]
            for c in by_key[key]:
                where = " › ".join(x for x in (c["section"], c["subsection"], c["paragraph"]) if x)
                lines += [f"- cid `{c['cid']}` — `{c['file']}:{c['line']}` — {where}",
                          f"  - before: {c['prev'][-400:]}", f"  - **sentence: {c['sentence']}**",
                          f"  - after: {c['next'][:400]}"]
            lines.append("")
        path = project.judge_dir / f"batch-{n:03d}.md"
        path.write_text("\n".join(lines))
        written.append(path)
    tpl = (resources.files("litreview") / "templates" / "cite-INSTRUCTIONS.md").read_text()
    (project.judge_dir / "INSTRUCTIONS.md").write_text(tpl.replace("{OUT}", str(project.out))
                                                       .replace("{ROOT}", str(project.root)))
    log(f"judge prepare: {len(todo)} pending occurrences of {len(by_key)} keys -> {len(written)} batches")
    return written


def known_ids(project: CiteProject) -> set[str]:
    ids = {r["paperId"] for r in read_jsonl(project.out / "known_papers.jsonl")}
    ids |= {(r.get("s2") or {}).get("paperId") for r in read_json(project.out / "resolved.json").values()}
    return {i for i in ids if i}


def validate_decision(d: dict, cits: dict[str, dict], known: set[str]) -> list[str]:
    errs = []
    cid = d.get("cid")
    if cid not in cits:
        return [f"unknown cid {cid!r}"]
    if d.get("key") != cits[cid]["key"]:
        errs.append(f"{cid}: key {d.get('key')!r} should be {cits[cid]['key']!r}")
    if d.get("verdict") not in VERDICTS:
        errs.append(f"{cid}: verdict must be one of {VERDICTS}")
    if d.get("confidence") not in CONFIDENCE:
        errs.append(f"{cid}: confidence must be one of {CONFIDENCE}")
    for f in ("claim", "rationale"):
        if not isinstance(d.get(f), str) or not d[f].strip():
            errs.append(f"{cid}: {f} is required")
    c = d.get("contradiction")
    if not isinstance(c, dict) or c.get("status") not in CONTRADICTION:
        errs.append(f"{cid}: contradiction.status must be one of {CONTRADICTION}")
    elif c["status"] != "none" and not (c.get("details") or "").strip():
        errs.append(f"{cid}: contradiction.details is required when status is {c['status']}")
    alts = d.get("alternatives") or []
    if not isinstance(alts, list):
        errs.append(f"{cid}: alternatives must be a list")
    else:
        for a in alts:
            if not isinstance(a, dict) or not a.get("s2_id") or not a.get("reason"):
                errs.append(f"{cid}: every alternative needs s2_id and reason")
            elif a["s2_id"] not in known:
                errs.append(f"{cid}: alternative {a['s2_id']} was never returned by `cite search/lookup/refs`")
    if d.get("verdict") in ("weak", "wrong-source") and not alts and not (d.get("no_alternative_reason") or "").strip():
        errs.append(f"{cid}: a weak/wrong-source verdict needs alternatives or no_alternative_reason")
    return errs


def judge_merge(project: CiteProject) -> dict:
    cits = {c["cid"]: c for c in read_jsonl(project.out / "citations.jsonl")}
    judged = read_json(project.out / "judgements.json")
    ft = read_json(project.out / "fulltext.json")
    known = known_ids(project)
    titles = {r["paperId"]: r.get("title") for r in read_jsonl(project.out / "known_papers.jsonl")}
    merged_dir = project.judge_dir / "merged"
    merged_dir.mkdir(parents=True, exist_ok=True)
    ok = bad = 0
    for path in sorted(project.judge_dir.glob("decisions-*.json")):
        try:
            items = json.loads(path.read_text())
            assert isinstance(items, list)
        except (json.JSONDecodeError, AssertionError):
            log(f"  {path.name}: not a JSON list; skipped")
            bad += 1
            continue
        errs = [e for d in items for e in validate_decision(d, cits, known)]
        batch = path.with_name(path.name.replace("decisions-", "batch-").replace(".json", ".md"))
        expected = set(re.findall(r"cid `([0-9a-f]{12})`", batch.read_text())) if batch.exists() else set()
        missing = expected - {d.get("cid") for d in items}
        if missing:
            errs.append(f"missing answers for {sorted(missing)}")
        if errs:
            log(f"  {path.name}: {len(errs)} problems, not merged:\n    " + "\n    ".join(errs[:20]))
            bad += 1
            continue
        for d in items:
            for a in d.get("alternatives") or []:
                a.setdefault("title", titles.get(a["s2_id"]))
            judged[d["cid"]] = {**d, "fulltext_sha": current_sha(ft, d["key"]), "judged_at": date.today().isoformat(),
                                "batch": path.name}
        path.rename(merged_dir / path.name)
        if batch.exists():
            batch.rename(merged_dir / batch.name)
        ok += 1
    write_json(project.out / "judgements.json", dict(sorted(judged.items())))
    log(f"judge merge: {ok} files merged, {bad} rejected; {len(judged)} judgements, "
        f"{len(pending(project))} occurrences still pending")
    return judged


# --------------------------------------------------------------------------- S2 helpers for the agent

def fmt_paper(p: dict) -> str:
    authors = [a.get("name") for a in p.get("authors") or []]
    who = (authors[0] + (" et al." if len(authors) > 1 else "")) if authors else "?"
    ext = p.get("externalIds") or {}
    ids = " ".join(x for x in (f"arXiv:{ext['ArXiv']}" if ext.get("ArXiv") else "",
                               f"doi:{ext['DOI']}" if ext.get("DOI") else "") if x)
    return (f"{p.get('paperId')}  {p.get('year') or '----'}  {p.get('citationCount') or 0:>6} cit.  "
            f"{who} — {p.get('title')} [{p.get('venue') or '-'}] {ids}")


def search(project: CiteProject, query: str, limit: int = 10, year: str | None = None) -> list[dict]:
    params = {"query": query, "fields": S2_LIST_FIELDS, "limit": limit}
    if year:
        params["year"] = year
    data = s2(project).request("GET", f"{S2_API}/paper/search", params=params, allow_404=True) or {}
    papers = data.get("data") or []
    register_papers(project, papers)
    for p in papers:
        print(fmt_paper(p))
    if not papers:
        print("(no results)")
    return papers


def lookup(project: CiteProject, pid: str) -> dict | None:
    p = s2(project).request("GET", f"{S2_API}/paper/{pid}", params={"fields": S2_PAPER_FIELDS}, allow_404=True)
    if not p:
        print(f"{pid}: not found")
        return None
    register_papers(project, [p])
    print(fmt_paper(p))
    print(f"venue: {s2_venue(p)}")
    print(f"abstract: {clean(p.get('abstract'))}")
    return p


def refs(project: CiteProject, pid: str, direction: str = "references", limit: int = 100) -> list[dict]:
    data = s2(project).request("GET", f"{S2_API}/paper/{pid}/{direction}",
                               params={"fields": S2_LIST_FIELDS, "limit": limit}, allow_404=True) or {}
    key = "citedPaper" if direction == "references" else "citingPaper"
    papers = [x[key] for x in data.get("data") or [] if x.get(key) and x[key].get("paperId")]
    papers.sort(key=lambda p: -(p.get("citationCount") or 0))
    register_papers(project, papers)
    for p in papers:
        print(fmt_paper(p))
    return papers


# --------------------------------------------------------------------------- 8. report

def md_escape(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")


def report(project: CiteProject) -> Path:
    cits = read_jsonl(project.out / "citations.jsonl")
    judged = read_json(project.out / "judgements.json")
    bibcheck = read_json(project.out / "bib-check.json")
    resolved = read_json(project.out / "resolved.json")
    zot = read_json(project.out / "zotero.json")
    ft = read_json(project.out / "fulltext.json")
    keys = read_json(project.out / "keys.json")
    bib = read_bib_full(project.bib_path)
    pend = {c["cid"] for c in pending(project)}

    verdicts: dict[str, int] = {}
    contra: dict[str, int] = {}
    for c in cits:
        j = judged.get(c["cid"])
        v = "pending" if c["cid"] in pend or not j else j["verdict"]
        verdicts[v] = verdicts.get(v, 0) + 1
        if j and c["cid"] not in pend:
            s = j["contradiction"]["status"]
            contra[s] = contra.get(s, 0) + 1
    bstat: dict[str, int] = {}
    for k, v in bibcheck.items():
        bstat[v["status"]] = bstat.get(v["status"], 0) + 1
    cited = sorted({c["key"] for c in cits})

    L = ["---", "title: Citation audit", "---", "",
         f"Generated by `litreview cite report` on {date.today().isoformat()}. **Do not edit; rerun** "
         "(`litreview cite all`, then judge the pending batches). Judgements are cached per citing sentence, "
         "so only changed sentences are re-judged.", "",
         "## Summary", "",
         "| | |", "|---|---|",
         f"| citation occurrences | {len(cits)} ({len(cited)} distinct keys) |",
         "| fit | " + ", ".join(f"{k}: {verdicts[k]}" for k in (*VERDICTS, "pending") if k in verdicts) + " |",
         "| contradictions | " + (", ".join(f"{k}: {contra[k]}" for k in CONTRADICTION if k in contra) or "-") + " |",
         "| bib check | " + ", ".join(f"{k}: {v}" for k, v in sorted(bstat.items())) + " — details in `citeaudit/bib-report.md` |",
         f"| in Zotero | {sum(1 for k in bib if k in zot)}/{len(bib)} "
         f"({sum(1 for k in bib if (zot.get(k) or {}).get('pdf') == 'attached')} with PDF) |",
         f"| full text read | {sum(1 for k in cited if current_sha(ft, k))}/{len(cited)} cited keys |"]
    if keys.get("missing_in_bib"):
        L.append(f"| cited but not in bib | {', '.join(keys['missing_in_bib'])} |")
    if keys.get("uncited_in_bib"):
        L.append(f"| in bib but not cited | {', '.join(f'`{k}`' for k in keys['uncited_in_bib'])} |")
    L.append("")

    def jline(c: dict, j: dict) -> str:
        return f"`{c['file']}:{c['line']}` {{cite:p}}`{c['key']}` — {j['rationale']}"

    L += ["## Action items", ""]
    items = 0
    for title, pred in (("Unacknowledged contradictions", lambda j: j["contradiction"]["status"] == "unacknowledged"),
                        ("Wrong source", lambda j: j["verdict"] == "wrong-source"),
                        ("Weak fit", lambda j: j["verdict"] == "weak")):
        hits = [(c, judged[c["cid"]]) for c in cits if c["cid"] in judged and c["cid"] not in pend and pred(judged[c["cid"]])]
        if not hits:
            continue
        L += [f"### {title} ({len(hits)})", ""]
        for c, j in hits:
            extra = j["contradiction"]["details"] if title.startswith("Unack") else j["rationale"]
            alt = (j.get("alternatives") or [None])[0]
            L.append(f"- `{c['file']}:{c['line']}` `{c['key']}`: {extra}"
                     + (f" → consider *{alt.get('title')}* (`{alt['s2_id']}`)" if alt else ""))
            items += 1
        L.append("")
    bad = [k for k in cited if (bibcheck.get(k) or {}).get("status") in ("error", "should-fix", "unresolved")]
    if bad:
        L += [f"### Bibliography entries to fix ({len(bad)})", ""]
        for k in bad:
            fs = [f for f in bibcheck[k]["findings"] if f["severity"] != "cosmetic"]
            L.append(f"- `{k}` ({bibcheck[k]['status']}): " + "; ".join(f"{f['field']}: {f['message']}" for f in fs))
        L.append("")
        items += len(bad)
    if not items:
        L += ["None.", ""]

    L += ["## Citations by section", ""]
    by_sec: dict[str, list[dict]] = {}
    for c in cits:
        by_sec.setdefault(c["section"] or "(no section)", []).append(c)
    for sec, rows in by_sec.items():
        L += [f"### {sec}", ""]
        order: list[str] = []
        for c in rows:
            if c["key"] not in order:
                order.append(c["key"])
        for key in order:
            e = bib.get(key)
            r = resolved.get(key) or {}
            p = r.get("s2") or {}
            z = zot.get(key)
            status = (bibcheck.get(key) or {}).get("status", "?")
            title = delatex(e["title"]) if e else "(missing from bib)"
            L.append(f"#### `{key}` — {title}")
            L.append("")
            meta = [f"{{cite:t}}`{key}`" if e else key, f"bib: **{status}**"]
            if p.get("paperId"):
                meta.append(f"[S2](https://www.semanticscholar.org/paper/{p['paperId']})")
            meta.append(f"[Zotero](zotero://select/library/items/{z['item']})" if z else "Zotero: not filed")
            meta.append("full text" if current_sha(ft, key) else "abstract only")
            L += [" · ".join(meta), ""]
            for c in [x for x in rows if x["key"] == key]:
                j = judged.get(c["cid"])
                where = " › ".join(x for x in (c["subsection"], c["paragraph"]) if x)
                head = f"- `{c['file']}:{c['line']}`" + (f" ({where})" if where else "")
                if not j or c["cid"] in pend:
                    L += [head + " — *pending*", f"  > {md_escape(c['sentence'])}"]
                    continue
                L += [f"{head} — **{j['verdict']}** ({j['confidence']})",
                      f"  > {md_escape(c['sentence'])}",
                      f"  - *Claim:* {j['claim']}",
                      f"  - *Why:* {j['rationale']}"]
                if j.get("evidence"):
                    L.append(f"  - *Evidence:* {j['evidence']}")
                if j["contradiction"]["status"] != "none":
                    L.append(f"  - *Contradiction ({j['contradiction']['status']}):* {j['contradiction']['details']}")
                for a in j.get("alternatives") or []:
                    L.append(f"  - *Alternative:* {a.get('title') or a['s2_id']} "
                             f"([S2](https://www.semanticscholar.org/paper/{a['s2_id']})) — {a['reason']}")
                if j.get("no_alternative_reason"):
                    L.append(f"  - *No alternative:* {j['no_alternative_reason']}")
            L.append("")
    path = project.root / project.cfg["report"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L))
    log(f"report -> {project.rel(path)}")
    return path


# --------------------------------------------------------------------------- status / CLI

def status(project: CiteProject) -> None:
    cits = read_jsonl(project.out / "citations.jsonl")
    if not cits:
        print("nothing extracted yet: litreview cite all")
        return
    judged = read_json(project.out / "judgements.json")
    zt = zotero_todo(project) if (project.out / "resolved.json").exists() else []
    pend = pending(project)
    unanswered = [b for b in batch_files(project)
                  if not (project.judge_dir / b.name.replace("batch-", "decisions-").replace(".md", ".json")).exists()]
    answered = list(project.judge_dir.glob("decisions-*.json"))
    print(f"citations: {len(cits)} occurrences, {len(judged)} judged, {len(pend)} pending")
    print(f"batches:   {len(unanswered)} waiting for the agent, {len(answered)} answered and not merged")
    print(f"zotero:    {len(zt)} entries to file")
    nxt = ("litreview cite judge merge" if answered else
           "judge the batches (see judge/INSTRUCTIONS.md)" if unanswered else
           "litreview cite judge prepare" if pend else
           "file them with the Zotero MCP (litreview cite zotero-todo)" if zt else "litreview cite report")
    print(f"next:      {nxt}")


def add_parser(sub) -> None:
    cp = sub.add_parser("cite", help="citation audit of a paper (bib check, Zotero, fit of every \\cite)")
    cp.add_argument("--dir", help="paper folder (default: search upwards for citeaudit.yaml)")
    cs = cp.add_subparsers(dest="action", required=True)
    for name, h in (("extract", "\\cite occurrences -> citations.jsonl"),
                    ("resolve", "bib entries -> Semantic Scholar"),
                    ("verify", "bib vs. Semantic Scholar -> bib-report.md, bib-fixes.bib"),
                    ("report", "write the audit document"),
                    ("status", "what is pending, and the next command"),
                    ("zotero-todo", "JSON lines of entries still to file in Zotero")):
        cs.add_parser(name, help=h)
    p = cs.add_parser("fulltext", help="download PDFs and extract text")
    p.add_argument("--limit", type=int)
    p = cs.add_parser("all", help="extract, resolve, verify, fulltext, judge prepare, report")
    p.add_argument("--size", type=int)
    p = cs.add_parser("zotero-record", help="record a filed Zotero item")
    p.add_argument("key")
    p.add_argument("item", help="Zotero item key")
    p.add_argument("--pdf", choices=["attached", "missing"], default="attached")
    jp = cs.add_parser("judge", help="fit judging").add_subparsers(dest="judge_action", required=True)
    p = jp.add_parser("prepare")
    p.add_argument("--size", type=int, help="bib keys per batch")
    p.add_argument("--limit", type=int, help="at most N keys (pilot)")
    jp.add_parser("merge")
    p = cs.add_parser("search", help="Semantic Scholar relevance search")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--year", help="e.g. 2015- or 2018-2020")
    p = cs.add_parser("lookup", help="one Semantic Scholar paper (S2 id, ARXIV:..., DOI:...)")
    p.add_argument("id")
    p = cs.add_parser("refs", help="references (or --citations) of a paper, most cited first")
    p.add_argument("id")
    p.add_argument("--citations", action="store_true")
    p.add_argument("--limit", type=int, default=100)


def main(args) -> None:
    project = load_project(args.dir)
    load_s2_key(project.root)
    project.out.mkdir(parents=True, exist_ok=True)
    a = args.action
    if a in ("extract", "all"):
        extract(project)
    if a in ("resolve", "all"):
        resolve(project)
    if a in ("verify", "all"):
        verify(project)
    if a in ("fulltext", "all"):
        fulltext(project, getattr(args, "limit", None))
    if a == "all":
        judge_prepare(project, args.size)
        report(project)
        status(project)
    elif a == "report":
        report(project)
    elif a == "status":
        status(project)
    elif a == "zotero-todo":
        for t in zotero_todo(project):
            print(json.dumps(t))
    elif a == "zotero-record":
        zotero_record(project, args.key, args.item, args.pdf)
    elif a == "judge":
        if args.judge_action == "prepare":
            judge_prepare(project, args.size, args.limit)
        else:
            judge_merge(project)
    elif a == "search":
        search(project, args.query, args.limit, args.year)
    elif a == "lookup":
        lookup(project, args.id)
    elif a == "refs":
        refs(project, args.id, "citations" if args.citations else "references", args.limit)
