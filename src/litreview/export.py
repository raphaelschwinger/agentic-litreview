"""Export the kept papers: BibTeX, or identifiers for a reference manager.

    bib          out/kept.bib from Semantic Scholar's BibTeX for every kept paper (check the entries;
                 prefer the published version's metadata where there is one)
    identifiers  out/kept_identifiers.txt with one arXiv ID or DOI per line. Paste them into Zotero's
                 "Add Item by Identifier" (magic wand), which accepts many at once and fetches PDFs.

`--core` restricts the export to the core set of `litreview graph`; `--human` to rows a human has
checked (screened_by is neither agent nor jev) and kept as include.
"""

from __future__ import annotations

import csv

from .common import is_kept, log, s2_batch, s2_client, s2_id_of
from .config import Project


def selected_rows(project: Project, core: bool, human: bool) -> list[dict]:
    with project.sheet.open() as f:
        rows = list(csv.DictReader(f))
    if human:
        return [r for r in rows if r["decision"] == "include" and r["screened_by"] not in ("", "agent", "jev")]
    rows = [r for r in rows if is_kept(r)]
    if core:
        rows = [r for r in rows if r.get("core") == "yes"]
    return rows


def run(project: Project, what: str, core: bool, human: bool) -> None:
    rows = selected_rows(project, core, human)
    ids = [s for r in rows if (s := s2_id_of(r["id"]))]
    meta = s2_batch(s2_client(project), ids, "title,externalIds,citationStyles")
    if what == "bib":
        entries = [(meta.get(i) or {}).get("citationStyles", {}).get("bibtex") for i in ids]
        entries = [e.strip() for e in entries if e]
        (project.out / "kept.bib").write_text("\n\n".join(entries) + "\n")
        log(f"{len(entries)} BibTeX entries -> out/kept.bib ({len(rows) - len(entries)} without an entry)")
        return
    lines, missing = [], []
    for i in ids:
        ext = (meta.get(i) or {}).get("externalIds") or {}
        doi, arxiv = ext.get("DOI"), ext.get("ArXiv")
        if doi and doi.lower().startswith("10.48550/arxiv."):  # arXiv DOIs: use the arXiv ID
            arxiv, doi = arxiv or doi.split(".", 2)[2], None
        if doi:
            lines.append(doi)
        elif arxiv:
            lines.append(f"arXiv:{arxiv}")
        else:
            missing.append((meta.get(i) or {}).get("title") or i)
    (project.out / "kept_identifiers.txt").write_text("\n".join(lines) + "\n")
    log(f"{len(lines)} identifiers -> out/kept_identifiers.txt")
    if missing:
        log(f"{len(missing)} papers without DOI or arXiv ID (add by hand): " + "; ".join(missing[:15]))
