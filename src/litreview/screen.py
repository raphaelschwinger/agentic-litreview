"""Title/abstract screening by your coding agent or by TypeSafe Jev, and merging into the sheet.

    prepare   writes out/screening/batch-NNN.md (title + abstract of unscreened candidates) and
              out/screening/INSTRUCTIONS.md (criteria.md + the output format)
    jev       answers the pending batches with Jev (optional backend)
    merge     validates out/screening/decisions-NNN.tsv and applies them to out/candidates.csv
    status    pending batches and decision counts

Both backends write the same decision files, one tab-separated line per paper:

    <id> <decision> <category> <criterion> <test_1> ... <test_n> <note>

with one column per `screening.include_test` question (yes / no / unclear). `merge` keeps the
first-pass decision in `first_pass` and derives the final one strictly (stage B, `derive`): an
include or maybe stays included only if every include-test answer is yes. An exclusion is never
overruled. Rows a human has decided (screened_by not `agent`/`jev`) are never overwritten.
"""

from __future__ import annotations

import collections
import json
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor

from .common import clean, log, read_jsonl, read_sheet, write_sheet
from .config import Project

DECISIONS = ("include", "maybe", "exclude")
ANSWERS = ("yes", "no", "unclear")
MACHINE = ("agent", "jev")  # values of screened_by that merge may overwrite


# --------------------------------------------------------------------------- format

def tests(project: Project) -> dict[str, dict]:
    return project.cfg["screening"].get("include_test") or {}


def columns(project: Project) -> list[str]:
    return ["id", "decision", "category", "criterion", *tests(project), "note"]


def instructions(project: Project) -> str:
    """The full prompt for a screening agent: the project's criteria plus the output format."""
    cfg = project.cfg["screening"]
    path = project.path(cfg.get("instructions"))
    criteria = path.read_text().strip() if path and path.exists() else "(criteria.md is missing)"
    cats = project.categories
    tq = tests(project)
    lines = [criteria, "", "---", "", "## Your task", "",
             "You get one batch file (`batch-NNN.md`) with the title and abstract of each paper. Decide every",
             "paper on its title and abstract, and write `decisions-NNN.tsv` (same number) next to the batch file.", ""]
    if tq:
        lines += ["### Include test", "",
                  "For every paper you mark **include** or **maybe**, answer each question with `yes`, `no` or",
                  "`unclear`. An include needs `yes` everywhere: a `no` makes it an exclude, an `unclear` a maybe.",
                  "For excludes you may leave these columns empty.", ""]
        for key, q in tq.items():
            lines.append(f"- `{key}`: {q['question']}")
            if q.get("yes"):
                lines.append(f"  - yes: {q['yes']}")
            if q.get("no"):
                lines.append(f"  - no: {q['no']}")
        lines.append("")
    lines += ["### Output format", "",
              f"One line per paper, **tab-separated**, exactly {len(columns(project))} fields, no header, no other text:", "",
              "```", "\t".join(f"<{c}>" for c in columns(project)), "```", "",
              "- `id`: copied exactly from the batch (e.g. `S2:0a1b2c...`).",
              "- `decision`: `include`, `maybe` or `exclude`."]
    if cats:
        lines.append(f"- `category`: one of {', '.join(f'`{c}`' for c in cats)}; several joined with `/`; "
                     "empty for excludes that fit none.")
    else:
        lines.append("- `category`: leave empty (the project defines no categories).")
    crit = project.cfg["screening"].get("criteria") or {}
    codes = ", ".join(f"`{c}`" for c in crit) if crit else "a short code"
    lines.append(f"- `criterion`: for excludes the most specific violated criterion ({codes}); empty otherwise.")
    for key in tq:
        lines.append(f"- `{key}`: `yes`, `no` or `unclear` (see the include test).")
    lines += ["- `note`: at most ~15 words, specific to this paper (for include/maybe: what makes it fit).", "",
              "Every paper of the batch gets exactly one line. Write the file in one go when you are done.", "",
              "## Judge every paper yourself", "",
              "Never write a script, keyword rule or regular expression that assigns decisions. Read each",
              "title and abstract and decide individually. Notes must be specific to the paper: files in which",
              "one note is repeated for many papers are rejected automatically. A missing abstract is never",
              "by itself a reason to exclude; use `maybe` if the title could be in scope.", ""]
    return "\n".join(lines)


def parse_batch(text: str) -> list[str]:
    return [m.strip() for m in re.findall(r"^## (\S+)", text, flags=re.M)]


def batch_number(name: str) -> str:
    return re.search(r"(\d+)", name).group(1)


def decided_ids(project: Project) -> set[str]:
    return {line.split("\t", 1)[0].strip() for p in project.screen_dir.glob("decisions-*.tsv")
            for line in p.read_text().splitlines() if line.strip()}


def pending_batches(project: Project) -> list[tuple[str, int, int]]:
    """(batch file, papers, papers with a decision line) for batches that are not complete."""
    done = decided_ids(project)
    out = []
    for b in sorted(project.screen_dir.glob("batch-*.md")):
        ids = parse_batch(b.read_text())
        n_done = sum(1 for i in ids if i in done)
        if n_done < len(ids):
            out.append((b.name, len(ids), n_done))
    return out


# --------------------------------------------------------------------------- prepare

def prepare(project: Project, size: int | None, tiers: list[str] | None, limit: int | None) -> None:
    sd = project.screen_dir
    sd.mkdir(parents=True, exist_ok=True)
    (sd / "INSTRUCTIONS.md").write_text(instructions(project))
    _, rows = read_sheet(project)
    abstracts = {r["id"]: r for r in read_jsonl(project.out / "candidates.jsonl")}
    in_batches = {i for b in sd.glob("batch-*.md") for i in parse_batch(b.read_text())}
    todo = [r for r in rows if not r["decision"] and r["id"] not in in_batches
            and (not tiers or r["tier"] in tiers)]
    if limit:
        todo = todo[:limit]
    size = size or int(project.cfg["screening"]["batch_size"])
    start = max((int(batch_number(b.name)) for b in sd.glob("batch-*.md")), default=0)
    for k in range(0, len(todo), size):
        n = start + k // size + 1
        lines = [f"# Screening batch {n:03d}", "",
                 f"Decide every paper below as described in `INSTRUCTIONS.md` and write `decisions-{n:03d}.tsv`.", ""]
        for r in todo[k:k + size]:
            ab = clean((abstracts.get(r["id"]) or {}).get("abstract")) or "(no abstract available)"
            lines += [f"## {r['id']}", f"{r['title']} ({r['year']}; {r['venue'] or 'n/a'})", f"Abstract: {ab}", ""]
        (sd / f"batch-{n:03d}.md").write_text("\n".join(lines))
    n_new = -(-len(todo) // size)
    log(f"{len(todo)} candidates in {n_new} new batches of up to {size} (out/screening/batch-*.md)")
    pend = pending_batches(project)
    if pend and project.cfg["screening"]["backend"] == "agent":
        log(f"{len(pend)} batches are waiting for decisions. Ask your coding agent, e.g.:\n"
            f"  \"Screen the pending batches: for each out/screening/batch-NNN.md start one subagent that reads\n"
            f"   out/screening/INSTRUCTIONS.md and that batch and writes out/screening/decisions-NNN.tsv.\n"
            f"   Then run `litreview screen merge`.\"")
    elif pend:
        log("run `litreview screen jev` to screen them with Jev")


# --------------------------------------------------------------------------- merge

def split_category(project: Project, value: str) -> tuple[str, list[str]]:
    """Valid category codes joined with '/', and the unknown parts."""
    parts = [p.strip() for p in re.split(r"[/,;]", value or "") if p.strip()]
    if not project.categories:
        return "/".join(parts), []
    lookup = {c.lower(): c for c in project.categories}
    good = [lookup[p.lower()] for p in parts if p.lower() in lookup]
    bad = [p for p in parts if p.lower() not in lookup and p.lower() not in ("none", "-")]
    return "/".join(good), bad


def normalize_answer(value: str) -> str:
    v = (value or "").strip().lower()
    for a in ANSWERS:
        if v.startswith(a):
            return a
    return "" if not v else "unclear"


def derive(project: Project, decision: str, category: str, criterion: str, answers: dict[str, str],
           title: str = "", category_none: bool = False) -> tuple[str, str, bool]:
    """Stage B: the final (decision, criterion, safety_net_applied) from the first-pass fields."""
    cfg = project.cfg["screening"]
    if decision == "exclude":
        return "exclude", criterion, False
    result: tuple[str, str] | None = None
    if criterion and criterion.upper().startswith("E"):
        result = ("exclude", criterion)
    elif category_none:
        result = ("exclude", cfg.get("category_none_criterion") or "")
    else:
        for key, q in tests(project).items():
            if answers.get(key) == "no":
                result = ("exclude", q.get("criterion") or "")
                break
    if result is None:
        if not tests(project):
            return decision, "", False  # no include test: the first-pass decision stands
        if any(answers.get(k) in ("", "unclear", None) for k in tests(project)):
            return "maybe", "", False
        return "include", "", False
    net = cfg.get("safety_net_title")
    if net and title and re.search(net, title, re.I) and not result[1].upper().startswith("E"):
        return "maybe", "", True
    return result[0], result[1], False


def is_boilerplate(lines: list[list[str]]) -> str | None:
    """A note repeated for more than half of >= 10 includes/maybes means the file was not judged per paper."""
    notes = [ln[-1].strip().lower() for ln in lines if ln[1] in ("include", "maybe") and ln[-1].strip()]
    if len(notes) < 10:
        return None
    note, n = collections.Counter(notes).most_common(1)[0]
    return f"note {note!r} repeated for {n} of {len(notes)} includes/maybes" if n > len(notes) / 2 else None


def merge(project: Project, screened_by: str | None = None) -> dict:
    fields, rows = read_sheet(project)
    by_id = {r["id"]: r for r in rows}
    ncol = len(columns(project))
    test_keys = list(tests(project))
    stats = collections.Counter()
    problems: list[str] = []
    rejected = project.screen_dir / "rejected"
    for path in sorted(project.screen_dir.glob("decisions-*.tsv")):
        parsed = []
        for k, line in enumerate(path.read_text().splitlines(), 1):
            if not line.strip():
                continue
            parts = [p.strip() for p in line.split("\t")]
            if len(parts) < ncol:
                parts += [""] * (ncol - len(parts))
            elif len(parts) > ncol:  # tabs inside the note
                parts = parts[:ncol - 1] + [" ".join(parts[ncol - 1:])]
            parts[1] = parts[1].lower()
            if parts[1] not in DECISIONS:
                stats["malformed"] += 1
                problems.append(f"{path.name}:{k}: decision {parts[1]!r} is not include/maybe/exclude")
                continue
            parsed.append(parts)
        why = is_boilerplate(parsed)
        if why:
            rejected.mkdir(exist_ok=True)
            shutil.move(str(path), rejected / path.name)
            problems.append(f"{path.name}: REJECTED ({why}); moved to out/screening/rejected/, screen the batch again")
            stats["files_rejected"] += 1
            continue
        for parts in parsed:
            rid, decision, category, criterion = parts[:4]
            answers = {key: normalize_answer(v) for key, v in zip(test_keys, parts[4:4 + len(test_keys)])}
            note = parts[-1]
            backend = screened_by or ("jev" if note.startswith("jev p(") else "agent")
            row = by_id.get(rid)
            stats["lines"] += 1
            if row is None:
                stats["unknown_id"] += 1
                problems.append(f"{path.name}: unknown id {rid}")
                continue
            if row["decision"] and row.get("screened_by") not in MACHINE:
                stats["kept_human"] += 1
                continue
            cat, bad = split_category(project, category)
            if bad:
                problems.append(f"{path.name}: {rid}: unknown category {'/'.join(bad)}")
            final, crit, net = derive(project, decision, cat, criterion, answers, row["title"],
                                      category_none=category.strip().lower() == "none")
            stats["safety_net"] += net
            stats["changed_by_stage_b"] += final != decision
            if test_keys:
                note = "; ".join(f"{k}={answers[k] or '-'}" for k in test_keys) + (f" | {note}" if note else "")
            row.update(decision=final, category=cat, criterion=crit,
                       note=note, screened_by=backend, first_pass=decision)
            stats["applied"] += 1
    write_sheet(project, fields, rows)
    final = collections.Counter(r["decision"] or "unscreened" for r in rows)
    summary = {**{k: v for k, v in stats.items() if v}, **{f"total_{k}": v for k, v in sorted(final.items())}}
    for p in problems[:30]:
        log(f"  {p}")
    if len(problems) > 30:
        log(f"  ... {len(problems) - 30} more problems")
    log(json.dumps(summary))
    return summary


def status(project: Project) -> None:
    _, rows = read_sheet(project)
    c = collections.Counter(r["decision"] or "unscreened" for r in rows)
    by = collections.Counter(r["screened_by"] for r in rows if r["screened_by"])
    log(f"decisions: {dict(c)}; screened_by: {dict(by)}")
    pend = pending_batches(project)
    log(f"{len(pend)} batches pending" + "".join(f"\n  {b}: {d}/{n} decided" for b, n, d in pend[:20]))


# --------------------------------------------------------------------------- Jev backend

def jev_questions(project: Project) -> dict:
    cfg = project.cfg["screening"]
    path = project.path(cfg.get("instructions"))
    criteria = path.read_text() if path and path.exists() else ""
    criteria = criteria.split("## Judge every paper yourself")[0]
    q: dict = {
        "decision": {
            "type": "choice",
            "instructions": criteria + "\n\nDecide for this paper (title and abstract only).",
            "criteria": {
                "include": "satisfies all inclusion criteria and no exclusion criterion applies",
                "maybe": "plausible, but one of the criteria is unclear from the text",
                "exclude": "clearly violates at least one inclusion or exclusion criterion"}},
    }
    if project.categories:
        q["category"] = {"type": "choice", "instructions": "Which category does the paper's main contribution "
                         "belong to?", "criteria": {**project.categories, "none": "none of the categories applies"}}
    crit = cfg.get("criteria") or {}
    if crit:
        q["criterion"] = {"type": "choice", "instructions": "Which criterion does the paper violate most clearly? "
                          "Choose 'none' if it satisfies all of them.",
                          "criteria": {"none": "satisfies all criteria", **crit}}
    for key, t in tests(project).items():
        q[f"test.{key}"] = {"type": "noul", "instructions": t["question"],
                            "criteria": {"true": t.get("yes") or "yes", "false": t.get("no") or "no"}}
    return q


def jev_line(project: Project, ans: dict) -> str:
    cfg = project.cfg["screening"]["jev"]
    yes, no = float(cfg["yes"]), float(cfg["no"])
    a = ans["answers"]
    decision = a["decision"]["choice"]
    probs = a["decision"].get("probabilities") or {}
    category = ""
    if "category" in a:
        category = a["category"]["choice"]
        if category != "none" and a["category"].get("confidence", 1) < float(cfg["min_category_confidence"]):
            category = ""
    criterion = ""
    if "criterion" in a:
        crit, cp = a["criterion"]["choice"], a["criterion"].get("probabilities") or {}
        if decision == "exclude" and crit != "none":
            criterion = crit
        elif crit.upper().startswith("E") and cp.get(crit, 0) >= yes:  # hard exclusion on an include/maybe
            criterion = crit
    answers = []
    for key in tests(project):
        p = a[f"test.{key}"]["noul"]
        answers.append("yes" if p >= yes else "no" if p <= no else "unclear")
    note = (f"jev p(inc/maybe/exc)={probs.get('include', 0):.2f}/{probs.get('maybe', 0):.2f}/"
            f"{probs.get('exclude', 0):.2f}" +
            "".join(f" {k}={a[f'test.{k}']['noul']:.2f}" for k in tests(project)))
    return "\t".join([ans["id"], decision, category, criterion, *answers, note])


def run_jev(project: Project, max_cost: float | None, workers: int | None, limit: int | None, model: str | None) -> None:
    from .jev import Budget, ask, require_key
    require_key()
    cfg = project.cfg["screening"]["jev"]
    model = model or cfg["model"]
    sd = project.screen_dir
    cache_path = sd / "jev_answers.jsonl"
    cache = {a["id"]: a for a in read_jsonl(cache_path)}
    papers = {r["id"]: r for r in read_jsonl(project.out / "candidates.jsonl")}
    budget = Budget(max_cost, sd / "api_log.jsonl")
    questions = jev_questions(project)
    lock = threading.Lock()
    done = decided_ids(project)
    total = 0
    batches = [b for b, _, _ in pending_batches(project)]
    if limit:
        batches = batches[:limit]
    for name in batches:
        out_path = sd / f"decisions-{batch_number(name)}.tsv"
        ids = [i for i in parse_batch((sd / name).read_text()) if i not in done]
        if budget.exhausted():
            break

        def work(rid):
            if rid in cache:
                return cache[rid]
            if budget.exhausted():
                return None
            p = papers.get(rid) or {}
            state = {"title": p.get("title", ""), "abstract": clean(p.get("abstract")) or "(no abstract)"}
            ans = ask(rid, state, questions, model, budget, title=project.cfg["title"][:60], timeout=120)
            with lock:
                cache[rid] = ans
                with cache_path.open("a") as f:
                    f.write(json.dumps(ans) + "\n")
            return ans

        with ThreadPoolExecutor(workers or int(cfg["workers"])) as pool:
            answers = [a for a in pool.map(work, ids) if a]
        with out_path.open("a") as f:
            f.write("".join(jev_line(project, a) + "\n" for a in answers))
        total += len(answers)
        log(f"  {name}: {len(answers)} papers, total {total}, cost ${budget.total:.3f}")
    if budget.exhausted():
        log(f"stopped: cost cap ${max_cost} reached; rerun to continue")
    log(f"jev: {total} decisions written (cost of this run ${budget.total:.3f}); now run `litreview screen merge`")


def smoke_jev(project: Project, model: str | None) -> None:
    """One request on the first candidate: checks the key and shows the answer format."""
    import os
    from pathlib import Path

    from .jev import Budget, ask, require_key
    require_key()
    papers = read_jsonl(project.out / "candidates.jsonl")
    p = papers[0] if papers else {"id": "smoke", "title": "Example paper", "abstract": "An example abstract."}
    ans = ask(p["id"], {"title": p["title"], "abstract": clean(p.get("abstract"))}, jev_questions(project),
              model or project.cfg["screening"]["jev"]["model"], Budget(None, Path(os.devnull)))
    print(json.dumps(ans, indent=2))
    print(jev_line(project, ans))
