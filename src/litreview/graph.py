"""Citation graph among the kept papers, clusters, a core set for the human check, and a recall check.

Global citation counts measure popularity across a whole field, not importance for your review.
This step builds the citation graph among the kept papers only and scores each paper by

    local_cites    how many kept papers cite it
    pagerank       PageRank on the same graph
    seed_refs      how many seed papers it cites (coupling to what you already know; the only
                   signal that works for papers too new to be cited)

core_score is the mean of the three percentiles within the publication-year cohort (years up to
`early_cohort` form one cohort), so new papers are only compared with each other. Papers are
clustered by bibliographic coupling (shared references, cosine-normalised, Louvain). The
`global_top` most locally cited papers are always core; each cluster then gets a quota
proportional to sqrt(size), scaled to about `core_target` papers. The core set orders the human
check; it excludes nothing.

Outputs
    out/candidates.csv        columns local_cites, pagerank, core_score, cluster, core
    out/graph_metrics.csv     all signals per kept paper, sorted by core_score
    out/graph_clusters.md     clusters with categories, typical title terms and top papers
    out/graph_missing.csv     recall check: papers cited by >= missing_min_cites kept papers that
                              are neither kept nor in the bibliography, with their search status
    out/graph_duplicates.csv  likely versions of the same work
    out/graph_edges.csv, out/graph.gexf (Gephi), out/graph_log.json
"""

from __future__ import annotations

import collections
import csv
import math

import networkx as nx
from rapidfuzz import fuzz

from .common import (BibIndex, is_kept, known_bib, log, normalize_title, read_json, read_jsonl, read_sheet,
                     s2_batch, s2_client, s2_id_of, write_json, write_sheet)
from .config import Project

FIELDS = "title,authors,references.paperId,references.title,references.year"
COLUMNS = ["local_cites", "pagerank", "core_score", "cluster", "core"]
STOPWORDS = set("""a an the of for and in on with to from via by as at is are be its into using
towards toward based through what how can do does we our model models learning approach method methods
""".split())


def cohort_percentiles(values: dict[str, float], cohort: dict[str, str]) -> dict[str, float]:
    """Percentile rank (0-100, ties averaged) of each value within its cohort."""
    groups = collections.defaultdict(list)
    for pid, v in values.items():
        groups[cohort[pid]].append((v, pid))
    out = {}
    for items in groups.values():
        items.sort()
        n, i = len(items), 0
        while i < n:
            j = i
            while j + 1 < n and items[j + 1][0] == items[i][0]:
                j += 1
            pct = 100 * ((i + j) / 2 + 0.5) / n
            for _, pid in items[i:j + 1]:
                out[pid] = pct
            i = j + 1
    return out


def title_terms(title: str) -> list[str]:
    return [w for w in normalize_title(title).split() if len(w) > 2 and w not in STOPWORDS]


def cluster_label(titles: list[str], df_all: collections.Counter, n_all: int, k: int = 6) -> str:
    """Title terms over-represented in the cluster (frequency in cluster x log inverse frequency)."""
    tf = collections.Counter(t for title in titles for t in set(title_terms(title)))
    scored = {t: c * math.log(n_all / df_all[t]) for t, c in tf.items() if c >= 2}
    return ", ".join(t for t, _ in sorted(scored.items(), key=lambda x: -x[1])[:k])


def quotas(sizes: dict[int, int], target: int) -> dict[int, int]:
    total = sum(math.sqrt(s) for s in sizes.values()) or 1
    return {c: min(s, max(1, round(target * math.sqrt(s) / total))) for c, s in sizes.items()}


def run(project: Project) -> None:
    cfg = project.cfg["graph"]
    fields, rows = read_sheet(project)
    for col in COLUMNS:
        if col not in fields:
            fields.append(col)
    kept = {s2_id_of(r["id"]): r for r in rows if is_kept(r) and s2_id_of(r["id"])}
    if len(kept) < 3:
        raise SystemExit(f"only {len(kept)} kept papers with a Semantic Scholar id; screen (and select) first")
    pubdate = {s2_id_of(j["id"]): j.get("publication_date") for j in read_jsonl(project.out / "selection.jsonl")}
    seeds = {v["s2_id"] for v in read_json(project.out / "seeds.json").values() if v.get("s2_id")}
    log(f"{len(kept)} kept papers; fetching their references")
    papers = s2_batch(s2_client(project), sorted(kept), FIELDS, chunk=100)

    refs: dict[str, set[str]] = {}
    ref_meta: dict[str, dict] = {}
    for pid in kept:
        rs = (papers.get(pid) or {}).get("references") or []
        refs[pid] = {r["paperId"] for r in rs if r.get("paperId")}
        for r in rs:
            if r.get("paperId"):
                ref_meta.setdefault(r["paperId"], {"title": r.get("title"), "year": r.get("year")})

    # --- citation graph among the kept papers
    g = nx.DiGraph()
    g.add_nodes_from(kept)
    g.add_edges_from((a, b) for a, rs in refs.items() for b in rs if b in kept and b != a)
    pagerank = nx.pagerank(g, alpha=0.85)
    local = dict(g.in_degree())
    seed_refs = {pid: len(refs[pid] & seeds) for pid in kept}

    def year_of(pid: str) -> int:
        d = pubdate.get(pid) or kept[pid]["year"] or "0"
        return int(str(d)[:4])

    year = {pid: year_of(pid) for pid in kept}
    early = int(cfg["early_cohort"])
    cohort = {pid: f"<={early}" if y <= early else str(y) for pid, y in year.items()}
    pct = [cohort_percentiles(sig, cohort) for sig in (local, pagerank, seed_refs)]
    core_score = {pid: round(sum(p[pid] for p in pct) / 3, 1) for pid in kept}

    # --- bibliographic coupling and clusters
    citing = collections.defaultdict(list)
    for pid, rs in refs.items():
        for r in rs:
            citing[r].append(pid)
    shared = collections.Counter()
    for ps in citing.values():
        ps = sorted(ps)
        for i in range(len(ps)):
            for j in range(i + 1, len(ps)):
                shared[ps[i], ps[j]] += 1
    cg = nx.Graph()
    cg.add_nodes_from(kept)
    cg.add_weighted_edges_from((a, b, n / math.sqrt(len(refs[a]) * len(refs[b]))) for (a, b), n in shared.items())
    communities = nx.community.louvain_communities(cg, weight="weight", resolution=float(cfg["resolution"]), seed=0)
    communities = sorted(communities, key=len, reverse=True)
    min_cluster = int(cfg["min_cluster"])
    cluster = {pid: k + 1 for k, com in enumerate(communities) if len(com) >= min_cluster for pid in com}
    # Papers in small communities join the cluster they are most strongly linked to (coupling weight
    # plus direct citations); papers without any link stay unclustered (0).
    for pid in kept:
        if pid in cluster:
            continue
        links = collections.Counter()
        for nb, attr in cg[pid].items():
            if nb in cluster:
                links[cluster[nb]] += attr["weight"]
        for nb in list(g.predecessors(pid)) + list(g.successors(pid)):
            if nb in cluster:
                links[cluster[nb]] += 1
        cluster[pid] = links.most_common(1)[0][0] if links else 0
    sizes = collections.Counter(c for c in cluster.values() if c)

    global_top = int(cfg["global_top"])
    core = set(sorted(kept, key=lambda p: (-local[p], -core_score[p]))[:global_top])
    for c, q in quotas(sizes, max(0, int(cfg["core_target"]) - global_top)).items():
        members = sorted((p for p in kept if cluster[p] == c), key=lambda p: -core_score[p])
        core.update(members[:q])
    in_core = {c: sum(1 for p in core if cluster[p] == c) for c in sizes}

    # --- sheet
    for row in rows:
        pid = s2_id_of(row["id"])
        if pid in kept:
            row.update(local_cites=local[pid], pagerank=f"{1000 * pagerank[pid]:.3f}",
                       core_score=core_score[pid], cluster=cluster[pid], core="yes" if pid in core else "")
        else:
            row.update({c: "" for c in COLUMNS})
    write_sheet(project, fields, rows)

    out = project.out
    with (out / "graph_edges.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["citing", "cited"])
        w.writerows(sorted(g.edges()))

    def category(pid: str) -> str:
        return kept[pid]["category"] or kept[pid]["suggested_category"] or ""

    metrics = []
    for pid in sorted(kept, key=lambda p: -core_score[p]):
        glob = int(kept[pid]["citations"] or 0)
        metrics.append({"id": f"S2:{pid}", "title": kept[pid]["title"], "year": year[pid], "category": category(pid),
                        "cluster": cluster[pid], "core": "yes" if pid in core else "", "core_score": core_score[pid],
                        "local_cites": local[pid], "pagerank": f"{1000 * pagerank[pid]:.3f}",
                        "seed_refs": seed_refs[pid], "n_refs": len(refs[pid]), "global_cites": glob,
                        "pct_local": round(pct[0][pid], 1), "pct_pagerank": round(pct[1][pid], 1),
                        "pct_seed_refs": round(pct[2][pid], 1), "url": kept[pid]["url"]})
    with (out / "graph_metrics.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(metrics[0]))
        w.writeheader()
        w.writerows(metrics)

    # --- cluster report
    df_all = collections.Counter(t for p in kept for t in set(title_terms(kept[p]["title"])))
    labels: dict[int, str] = {}
    lines = ["# Citation-graph clusters", "", "Generated by `litreview graph`: clusters by bibliographic coupling "
             "among the kept papers. Core papers are **bold**.", "",
             "| Cluster | Size | Core | Categories | Typical title terms |", "|---|---|---|---|---|"]
    details = []
    for c in sorted(sizes):
        members = sorted((p for p in kept if cluster[p] == c), key=lambda p: -core_score[p])
        cats = collections.Counter(cat for p in members for cat in category(p).split("/") if cat)
        labels[c] = cluster_label([kept[p]["title"] for p in members], df_all, len(kept))
        cat_str = ", ".join(f"{k} {v}" for k, v in cats.most_common())
        lines.append(f"| {c} | {sizes[c]} | {in_core.get(c, 0)} | {cat_str} | {labels[c]} |")
        details += ["", f"## Cluster {c} ({sizes[c]} papers; {cat_str})", "", f"_Terms: {labels[c]}_", ""]
        for p in members[:max(15, in_core.get(c, 0))]:
            t = f"{kept[p]['title']} ({year[p]}, {category(p) or '-'}, score {core_score[p]}, local {local[p]})"
            details.append(f"- {'**' + t + '**' if p in core else t}")
    unclustered = sum(1 for c in cluster.values() if c == 0)
    lines += ["", f"{unclustered} papers have no link to any cluster (cluster 0, mostly without references in S2)."]
    (out / "graph_clusters.md").write_text("\n".join(lines + details) + "\n")

    # --- recall check: often-cited papers outside the kept set and the bibliography
    bib = BibIndex(known_bib(project))
    status: dict[str, str] = {}
    for r in read_jsonl(out / "merged.jsonl"):
        if r.get("s2_id") and r.get("bib_key"):
            status[r["s2_id"]] = f"bib:{r['bib_key']}"
    status.update({s: "bib (seed)" for s in seeds})
    for r in rows:
        pid = s2_id_of(r["id"])
        if pid and pid not in status and pid not in kept:
            status[pid] = f"candidate: {r['decision'] or 'unscreened'}" + (f", selection {r['selection']}" if r.get("selection") else "")
    excluded_path = out / "auto_excluded.csv"
    if excluded_path.exists():
        with excluded_path.open() as f:
            for r in csv.DictReader(f):
                pid = s2_id_of(r["id"])
                if pid:
                    status.setdefault(pid, f"auto-excluded ({r['reason'].split(':')[0]})")
    min_cites = int(cfg["missing_min_cites"])
    cited_by = collections.Counter(r for pid in kept for r in refs[pid])
    missing = [{"id": f"S2:{r}", "cited_by_kept": n, "title": ref_meta[r]["title"], "year": ref_meta[r]["year"],
                "status": status.get(r, "not found by the search")}
               for r, n in cited_by.most_common()
               if n >= min_cites and r not in kept and not status.get(r, "").startswith("bib")
               and not bib.lookup({"title": ref_meta[r]["title"]})]
    with (out / "graph_missing.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id", "cited_by_kept", "title", "year", "status"])
        w.writeheader()
        w.writerows(missing)

    # --- likely duplicates / versions of the same work
    first_author = {pid: (((papers.get(pid) or {}).get("authors") or [{}])[0] or {}).get("authorId") for pid in kept}
    ids = sorted(kept)
    dups = []
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if first_author[a] and first_author[a] == first_author[b]:
                sim = fuzz.token_set_ratio(normalize_title(kept[a]["title"]), normalize_title(kept[b]["title"]))
                if sim > 90:
                    dups.append({"id_a": f"S2:{a}", "title_a": kept[a]["title"], "id_b": f"S2:{b}",
                                 "title_b": kept[b]["title"], "similarity": round(sim)})
    with (out / "graph_duplicates.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id_a", "title_a", "id_b", "title_b", "similarity"])
        w.writeheader()
        w.writerows(dups)

    for pid in kept:
        g.nodes[pid].update(label=kept[pid]["title"][:80], year=year[pid], category=category(pid),
                            cluster=cluster[pid], core=pid in core, core_score=core_score[pid], local_cites=local[pid])
    nx.write_gexf(g, out / "graph.gexf")

    no_refs = sum(1 for pid in kept if not refs[pid])
    summary = {
        "kept": len(kept), "with_references": len(kept) - no_refs, "coverage": round(1 - no_refs / len(kept), 3),
        "edges": g.number_of_edges(), "isolated": sum(1 for p in kept if g.degree(p) == 0),
        "clusters": len(sizes), "unclustered": unclustered, "cluster_sizes": {c: sizes[c] for c in sorted(sizes)},
        "core": len(core), "core_target": int(cfg["core_target"]), "global_top": global_top,
        "resolution": float(cfg["resolution"]),
        "core_by_category": dict(collections.Counter(cat for p in core for cat in category(p).split("/") if cat).most_common()),
        "core_by_cluster": {c: n for c, n in sorted(in_core.items())},
        "cluster_labels": {c: labels[c] for c in sorted(labels)},
        "missing_min_cites": min_cites, "missing_listed": len(missing),
        "missing_not_found": sum(1 for m in missing if m["status"] == "not found by the search"),
        "duplicate_pairs": len(dups),
    }
    write_json(out / "graph_log.json", summary)
    log(f"{summary['edges']} citation links among {len(kept)} papers ({summary['coverage']:.0%} with references); "
        f"{len(sizes)} clusters; core set {len(core)}; {len(missing)} often-cited papers missing "
        f"({summary['missing_not_found']} never found by the search) -> out/graph_missing.csv")
