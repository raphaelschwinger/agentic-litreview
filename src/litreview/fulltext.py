"""Download PDFs of the kept papers (and the seeds) and extract their text for the data extraction.

Sources, in this order: arXiv (from the search metadata), then the open-access PDF link that
Semantic Scholar knows (`fulltext.open_access`). Papers with neither are extracted from title and
abstract only. Downloads run at one request per `fulltext.interval` seconds; files already present
are skipped, so interrupted runs resume.

    out/pdfs/<key>.pdf         downloaded PDFs
    out/fulltext/<key>.txt     text, cut before the references and capped at fulltext.max_chars
    out/fulltext_index.json    {paper id: {"key": ..., "source": ..., "status": "ok" | "no-pdf" | error}}
"""

from __future__ import annotations

import csv
import logging
import re
import time

import requests
from pypdf import PdfReader

from .common import is_kept, log, read_json, read_jsonl, s2_batch, s2_client, s2_id_of, write_json
from .config import Project

logging.getLogger("pypdf").setLevel(logging.ERROR)  # font warnings on many PDFs
REFERENCES = re.compile(r"\n\s*(References|REFERENCES|Bibliography|BIBLIOGRAPHY)\s*\n")


def papers(project: Project) -> dict[str, dict]:
    """{paper id: {arxiv, s2_id}} for the kept candidates and the resolved seeds."""
    merged = {f"S2:{r['s2_id']}": r for r in read_jsonl(project.out / "merged.jsonl") if r.get("s2_id")}
    out = {}
    with project.sheet.open() as f:
        for r in csv.DictReader(f):
            if is_kept(r):
                out[r["id"]] = {"arxiv": (merged.get(r["id"]) or {}).get("arxiv"), "s2_id": s2_id_of(r["id"])}
    for key, seed in read_json(project.out / "seeds.json").items():
        if seed.get("s2_id"):
            out[f"seed:{key}"] = {"arxiv": (merged.get(f"S2:{seed['s2_id']}") or {}).get("arxiv"), "s2_id": seed["s2_id"]}
    return out


def extract_text(pdf_path, max_chars: int) -> str:
    reader = PdfReader(str(pdf_path))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    matches = list(REFERENCES.finditer(text))
    if matches and matches[-1].start() > len(text) * 0.3:
        text = text[:matches[-1].start()]
    text = re.sub(r"[ \t]+", " ", text)
    return text[:max_chars]


def text_path(project: Project, entry: dict | None):
    if not entry or entry.get("status") != "ok":
        return None
    p = project.out / "fulltext" / f"{entry['key']}.txt"
    return p if p.exists() else None


def run(project: Project, limit: int | None) -> None:
    cfg = project.cfg["fulltext"]
    pdf_dir, txt_dir = project.out / "pdfs", project.out / "fulltext"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    txt_dir.mkdir(parents=True, exist_ok=True)
    index_path = project.out / "fulltext_index.json"
    index = read_json(index_path)
    todo = papers(project)
    if not todo:
        raise SystemExit("no kept papers yet: screen (and select) first")

    oa: dict[str, str] = {}
    if cfg.get("open_access"):
        need = [p["s2_id"] for p in todo.values() if not p["arxiv"] and p["s2_id"]]
        if need:
            meta = s2_batch(s2_client(project), need, "openAccessPdf")
            oa = {sid: ((m.get("openAccessPdf") or {}).get("url") or "") for sid, m in meta.items()}

    session = requests.Session()
    session.headers["User-Agent"] = project.cfg["outputs"]["user_agent"]
    interval, max_chars = float(cfg["interval"]), int(cfg["max_chars"])
    downloaded, last = 0, 0.0
    for k, (pid, p) in enumerate(todo.items(), 1):
        if p["arxiv"]:
            key, url, source = p["arxiv"], f"https://arxiv.org/pdf/{p['arxiv']}", "arxiv"
        elif oa.get(p["s2_id"] or ""):
            key, url, source = f"s2-{p['s2_id']}", oa[p["s2_id"]], "open-access"
        else:
            index[pid] = {"key": None, "source": None, "status": "no-pdf"}
            continue
        txt, pdf = txt_dir / f"{key}.txt", pdf_dir / f"{key}.pdf"
        if txt.exists():
            index[pid] = {"key": key, "source": source, "status": "ok"}
            continue
        if not pdf.exists():
            if limit and downloaded >= limit:
                break
            time.sleep(max(0.0, interval - (time.monotonic() - last)))
            last = time.monotonic()
            try:
                r = session.get(url, timeout=120)
                ok = r.status_code == 200 and r.content[:4] == b"%PDF"
            except requests.RequestException as e:
                ok, r = False, None
                log(f"  {key}: {e}")
            if not ok:
                index[pid] = {"key": key, "source": source, "status": f"download failed ({getattr(r, 'status_code', 'error')})"}
                continue
            pdf.write_bytes(r.content)
            downloaded += 1
        try:
            txt.write_text(extract_text(pdf, max_chars), errors="replace")
            index[pid] = {"key": key, "source": source, "status": "ok"}
        except Exception as e:  # pypdf raises many kinds of errors on broken PDFs
            index[pid] = {"key": key, "source": source, "status": f"parse failed ({type(e).__name__})"}
        if k % 25 == 0:
            write_json(index_path, index)
            log(f"  {k}/{len(todo)} papers, {downloaded} downloaded")
    write_json(index_path, index)
    counts: dict[str, int] = {}
    for v in index.values():
        s = v["status"].split(" (")[0]
        counts[s] = counts.get(s, 0) + 1
    log(f"full texts: {counts}")
