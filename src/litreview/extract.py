"""Data extraction: fill a table row per kept paper from its full text (or abstract).

The columns are defined in review.yaml (`extraction.columns`): each column has a question with an
`{option}` placeholder and a fixed vocabulary of options. A fixed vocabulary keeps the table
comparable across papers and lets you check the answers automatically.

    prepare   writes out/extraction/batch-NNN.md (paper, abstract, path of the full text) and
              out/extraction/INSTRUCTIONS.md for your coding agent
    jev       answers the pending batches with Jev, one yes/no question per option (optional)
    merge     validates out/extraction/answers-NNN.tsv and writes out/extraction.csv with
              metadata from Semantic Scholar

With `--seeds` every step runs on the seed papers instead (files `seeds-NNN.md`/`seed-answers-NNN.tsv`,
output out/extraction_seeds.csv). If `extraction.seed_reference` points to a CSV with your own
answers for the seeds (column `key` plus the column names, labels separated by `;`), merge also
writes out/extraction_seed_check.md: per column, how often at least one extracted label matches
yours and how many extracted labels match. Run this before trusting the table.

Answer files are tab-separated, one line per paper, no header:
    <id> <category> <column_1> ... <column_n>
with labels from the vocabulary joined by `; `, `n/s` if the paper does not say, and `other: <text>`
for something the vocabulary lacks.
"""

from __future__ import annotations

import collections
import csv
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from .common import clean, is_kept, log, read_json, read_jsonl, s2_batch, s2_client, s2_id_of
from .config import Project
from .fulltext import text_path

NOT_STATED = "n/s"


def vocab(project: Project) -> dict[str, list[tuple[str, str, str]]]:
    """column -> [(key, label, meaning)]; an option may be a plain string (label = key)."""
    out = {}
    for col, spec in (project.cfg["extraction"].get("columns") or {}).items():
        opts = []
        for key, o in spec["options"].items():
            if isinstance(o, dict):
                opts.append((key, str(o.get("label") or key), str(o.get("meaning") or o.get("label") or key)))
            else:
                opts.append((key, str(key), str(o)))
        out[col] = opts
    return out


def names(seeds: bool) -> tuple[str, str, str]:
    """(batch prefix, answer prefix, output csv name)."""
    return ("seeds-", "seed-answers-", "extraction_seeds.csv") if seeds else ("batch-", "answers-", "extraction.csv")


def load_papers(project: Project, seeds: bool) -> list[dict]:
    merged = {f"S2:{r['s2_id']}": r for r in read_jsonl(project.out / "merged.jsonl") if r.get("s2_id")}
    index = read_json(project.out / "fulltext_index.json")
    if seeds:
        rows = [{"id": f"seed:{k}", "s2_id": v["s2_id"]} for k, v in read_json(project.out / "seeds.json").items()
                if v.get("s2_id")]
    else:
        with project.sheet.open() as f:
            rows = [{"id": r["id"], "s2_id": s2_id_of(r["id"]), "core_score": float(r.get("core_score") or 0)}
                    for r in csv.DictReader(f) if is_kept(r)]
        rows.sort(key=lambda r: -r["core_score"])
    for r in rows:
        m = merged.get(f"S2:{r['s2_id']}") or {}
        r["title"], r["year"], r["abstract"] = m.get("title") or "", m.get("year"), clean(m.get("abstract"))
        r["text_path"] = text_path(project, index.get(r["id"]))
    return rows


def instructions(project: Project) -> str:
    cols = vocab(project)
    lines = [f"# Data extraction: {project.cfg['title']}", "",
             "You get one batch file with papers. For each paper read the full text (the path is given;",
             "if there is none, use title and abstract) and fill one table row.", ""]
    if project.categories:
        lines += ["## category", "", "Which category does the paper's main contribution belong to? One of:", ""]
        lines += [f"- `{c}`: {d}" for c, d in project.categories.items()] + [""]
    for col, opts in cols.items():
        q = project.cfg["extraction"]["columns"][col].get("question") or "{option}?"
        lines += [f"## {col}", "", f"Question for each option: _{q.replace('{option}', '<option>')}_", "",
                  "| label | meaning |", "|---|---|"]
        lines += [f"| `{label}` | {meaning} |" for _, label, meaning in opts] + [""]
    header = ["id", "category", *cols]
    lines += ["## Output format", "",
              "For `batch-NNN.md` write `answers-NNN.tsv` (for `seeds-NNN.md`: `seed-answers-NNN.tsv`) in the same",
              "folder. One line per paper, tab-separated, no header:", "",
              "```", "\t".join(f"<{h}>" for h in header), "```", "",
              "- Use the labels above, several joined with `; `, most important first.",
              f"- Write `{NOT_STATED}` if the paper does not say. Do not guess.",
              "- If the paper clearly uses something the vocabulary lacks, add `other: <short name>`.",
              "- Judge every paper from its own text; never fill cells with a script or keyword rule.", ""]
    return "\n".join(lines)


def pending(project: Project, seeds: bool) -> list[str]:
    bp, ap, _ = names(seeds)
    d = project.extract_dir
    done = {line.split("\t", 1)[0] for p in d.glob(f"{ap}*.tsv") for line in p.read_text().splitlines() if line.strip()}
    out = []
    for b in sorted(d.glob(f"{bp}*.md")):
        ids = re.findall(r"^## (\S+)", b.read_text(), flags=re.M)
        if any(i not in done for i in ids):
            out.append(b.name)
    return out


def prepare(project: Project, seeds: bool, size: int | None) -> None:
    d = project.extract_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / "INSTRUCTIONS.md").write_text(instructions(project))
    bp, _, _ = names(seeds)
    batched = {i for b in d.glob(f"{bp}*.md") for i in re.findall(r"^## (\S+)", b.read_text(), flags=re.M)}
    todo = [p for p in load_papers(project, seeds) if p["id"] not in batched]
    size = size or int(project.cfg["extraction"]["batch_size"])
    start = max((int(re.search(r"(\d+)", b.name).group(1)) for b in d.glob(f"{bp}*.md")), default=0)
    for k in range(0, len(todo), size):
        n = start + k // size + 1
        lines = [f"# Extraction batch {n:03d}", "", "Fill one row per paper as described in `INSTRUCTIONS.md`.", ""]
        for p in todo[k:k + size]:
            src = f"Full text: `{p['text_path'].relative_to(project.root)}`" if p["text_path"] else "Full text: none (use the abstract)"
            lines += [f"## {p['id']}", f"{p['title']} ({p['year']})", src, f"Abstract: {p['abstract'] or '(none)'}", ""]
        (d / f"{bp}{n:03d}.md").write_text("\n".join(lines))
    log(f"{len(todo)} papers in {-(-len(todo) // size)} new batches (out/extraction/{bp}*.md)")
    pend = pending(project, seeds)
    if pend and project.cfg["extraction"]["backend"] == "agent":
        _, ap, _ = names(seeds)
        log(f"{len(pend)} batches pending. Ask your coding agent to start one subagent per batch that reads\n"
            f"  out/extraction/INSTRUCTIONS.md and the batch, and writes out/extraction/{ap}NNN.tsv; then run\n"
            f"  `litreview extract merge{' --seeds' if seeds else ''}`.")


# --------------------------------------------------------------------------- Jev backend

def jev_questions(project: Project) -> dict:
    q: dict = {}
    if project.categories:
        q["category"] = {"type": "choice", "instructions": "Which category does the paper's main contribution belong to?",
                         "criteria": project.categories}
    for col, opts in vocab(project).items():
        template = project.cfg["extraction"]["columns"][col].get("question") or "Does the paper involve {option}?"
        for key, _, meaning in opts:
            q[f"{col}.{key}"] = {"type": "noul", "instructions": template.replace("{option}", meaning),
                                 "criteria": {"true": "yes, the text says so explicitly",
                                              "false": "no, or the text does not say so"}}
    return q


def jev_line(project: Project, ans: dict) -> str:
    a, thr = ans["answers"], float(project.cfg["extraction"]["threshold"])
    cells = [a["category"]["choice"] if "category" in a else ""]
    for col, opts in vocab(project).items():
        hits = sorted(((a.get(f"{col}.{key}", {}).get("noul", 0), label) for key, label, _ in opts), reverse=True)
        cells.append("; ".join(label for p, label in hits if p >= thr) or NOT_STATED)
    return "\t".join([ans["id"], *cells])


def run_jev(project: Project, seeds: bool, max_cost: float | None, workers: int | None, model: str | None) -> None:
    from .jev import Budget, JevError, ask, require_key
    require_key()
    d = project.extract_dir
    bp, ap, _ = names(seeds)
    cache_path = d / ("jev_seed_answers.jsonl" if seeds else "jev_answers.jsonl")
    cache = {a["id"]: a for a in read_jsonl(cache_path)}
    budget = Budget(max_cost, d / "api_log.jsonl")
    papers = {p["id"]: p for p in load_papers(project, seeds)}
    q, lock = jev_questions(project), threading.Lock()
    model = model or project.cfg["screening"]["jev"]["model"]
    log(f"{len(q)} questions per paper")

    def work(rid: str):
        if rid in cache:
            return cache[rid]
        if budget.exhausted() or rid not in papers:
            return None
        p = papers[rid]
        state = {"title": p["title"], "abstract": p["abstract"]}
        text = p["text_path"].read_text() if p["text_path"] else ""
        while True:
            if text:
                state["full_text"] = text
            try:
                ans = ask(rid, state, q, model, budget, title=project.cfg["title"][:60])
                break
            except JevError as e:  # too long: halve the full text, finally drop it
                if "max_tokens" not in str(e) or not text:
                    raise
                text = text[: len(text) // 2] if len(text) > 5000 else ""
                state.pop("full_text", None)
        with lock:
            cache[rid] = ans
            with cache_path.open("a") as f:
                f.write(json.dumps(ans) + "\n")
        return ans

    for name in pending(project, seeds):
        ids = re.findall(r"^## (\S+)", (d / name).read_text(), flags=re.M)
        out_path = d / f"{ap}{name[len(bp):-3]}.tsv"
        done = {line.split("\t", 1)[0] for line in out_path.read_text().splitlines()} if out_path.exists() else set()
        with ThreadPoolExecutor(workers or int(project.cfg["screening"]["jev"]["workers"])) as pool:
            answers = [a for a in pool.map(work, [i for i in ids if i not in done]) if a]
        with out_path.open("a") as f:
            f.write("".join(jev_line(project, a) + "\n" for a in answers))
        log(f"  {name}: {len(answers)} papers, cost ${budget.total:.3f}")
        if budget.exhausted():
            log("cost cap reached; rerun to continue")
            break
    log(f"extraction cost of this run ${budget.total:.3f}; now run `litreview extract merge{' --seeds' if seeds else ''}`")


# --------------------------------------------------------------------------- merge

def merge(project: Project, seeds: bool) -> None:
    d = project.extract_dir
    _, ap, out_name = names(seeds)
    cols = list(vocab(project))
    labels = {col: {label.lower() for _, label, _ in opts} for col, opts in vocab(project).items()}
    answers: dict[str, list[str]] = {}
    unknown = collections.Counter()
    for path in sorted(d.glob(f"{ap}*.tsv")):
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            parts = [p.strip() for p in line.split("\t")] + [""] * (len(cols) + 2)
            rid, cells = parts[0], parts[1:len(cols) + 2]
            for col, cell in zip(cols, cells[1:]):
                for lab in filter(None, (x.strip() for x in cell.split(";"))):
                    if lab.lower() not in labels[col] and lab != NOT_STATED and not lab.lower().startswith("other:"):
                        unknown[f"{col}: {lab}"] += 1
            answers[rid] = cells
    if unknown:
        log("labels outside the vocabulary (extend extraction.columns or correct the answers):")
        for k, n in unknown.most_common(20):
            log(f"  {n:4d}  {k}")
    papers = [p for p in load_papers(project, seeds) if p["id"] in answers]
    meta = s2_batch(s2_client(project), [p["s2_id"] for p in papers if p["s2_id"]], "title,year,venue,citationCount,authors,externalIds")
    rows = []
    for p in papers:
        m = meta.get(p["s2_id"] or "") or {}
        authors = m.get("authors") or []
        title = m.get("title") or p["title"]
        head, sep, _ = title.partition(":")
        cells = answers[p["id"]]
        rows.append({"id": p["id"], "title": title, "first_author": authors[0]["name"] if authors else "",
                     "approach": head.strip() if sep and len(head.split()) <= 4 else "",
                     "year": m.get("year") or p["year"] or "", "citations": m.get("citationCount") or 0,
                     "venue": m.get("venue") or "", "category": cells[0], **dict(zip(cols, cells[1:])),
                     "input": "fulltext" if p["text_path"] else "abstract",
                     "arxiv": (m.get("externalIds") or {}).get("ArXiv") or "", "doi": (m.get("externalIds") or {}).get("DOI") or ""})
    order = {c: k for k, c in enumerate(project.categories)}
    rows.sort(key=lambda r: order.get(r["category"].split("/")[0], 99))
    fields = ["id", "title", "first_author", "approach", "year", "citations", "venue", "category", *cols, "input", "arxiv", "doi"]
    with (project.out / out_name).open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    log(f"{len(rows)} rows -> out/{out_name}")
    if seeds and project.cfg["extraction"].get("seed_reference"):
        seed_check(project, rows, cols)


def seed_check(project: Project, rows: list[dict], cols: list[str]) -> None:
    ref_path = project.path(project.cfg["extraction"]["seed_reference"])
    if not ref_path or not ref_path.exists():
        log(f"seed reference {ref_path} not found; skipping the seed check")
        return
    with ref_path.open() as f:
        ref = {r["key"]: r for r in csv.DictReader(f)}

    def labels(cell: str) -> set[str]:
        return {x.strip().lower() for x in (cell or "").split(";") if x.strip() and x.strip() != NOT_STATED}

    lines = ["# Extraction check against your own answers for the seed papers", "",
             "*hit*: at least one extracted label matches yours; *precision*: share of extracted labels that match.", "",
             "| column | seeds | n/s | hit | precision |", "|---|---:|---:|---:|---:|"]
    misses = []
    for col in ["category", *cols]:
        n = ns = hit = matched = total = 0
        for r in rows:
            key = r["id"].split(":", 1)[1]
            if key not in ref or col not in ref[key]:
                continue
            n += 1
            got, want = labels(r[col]), labels(ref[key][col])
            if not got:
                ns += 1
                continue
            ok = got & want
            hit += bool(ok)
            matched += len(ok)
            total += len(got)
            if not ok:
                misses.append(f"| {key} | {col} | {ref[key][col]} | {r[col]} |")
        lines.append(f"| {col} | {n} | {ns} | {hit} ({hit / max(1, n):.0%}) | {matched / max(1, total):.0%} |")
    lines += ["", "## Misses", "", "| seed | column | yours | extracted |", "|---|---|---|---|", *misses]
    (project.out / "extraction_seed_check.md").write_text("\n".join(lines) + "\n")
    log("\n".join(lines[4:5 + len(cols) + 1]))
