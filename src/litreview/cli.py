"""litreview: semi-systematic literature reviews with a coding agent.

Pipeline (run inside a project folder, i.e. one with a review.yaml):

  init DIR            create a project from the templates
  status              what is done, and the next command
  search              keyword search (Semantic Scholar, optionally OpenAlex)
  snowball            backward/forward snowballing from the seeds
  dedupe              merge, deduplicate, match against the bibliography
  prescreen           automatic rules, ranking, screening sheet out/candidates.csv
  collect             search + snowball + dedupe + prescreen in one go
  screen ...          prepare | jev | smoke | merge | status   (title/abstract screening)
  select              optional venue/citation selection of the includes
  graph               citation graph, clusters, core set, recall check
  fulltext            download PDFs and extract text of the kept papers
  extract ...         prepare | jev | merge   (data extraction table)
  stats               counts, PRISMA flow diagram, LaTeX macros
  export bib|identifiers
  cite ...            citation audit of a paper (run in the paper repo; see `litreview cite -h`)
"""

from __future__ import annotations

import argparse
from importlib import resources
from pathlib import Path

from . import __version__
from .config import CONFIG_NAME, find_project

ENV_FILE = Path.home() / ".config" / "litreview.env"


def load_env_file(path: Path = ENV_FILE) -> None:
    """Read KEY=value lines (API keys) from ~/.config/litreview.env, outside every repository.

    Variables already set in the environment win.
    """
    import os
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.removeprefix("export ").partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def init(directory: str, title: str | None, force: bool) -> None:
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    if (root / CONFIG_NAME).exists() and not force:
        raise SystemExit(f"{root / CONFIG_NAME} exists (use --force to overwrite the templates)")
    tpl = resources.files("litreview") / "templates"
    for name, target in [("review.yaml", CONFIG_NAME), ("criteria.md", "criteria.md"), ("AGENTS.md", "AGENTS.md"),
                         ("gitignore", ".gitignore")]:
        text = (tpl / name).read_text()
        if title:
            text = text.replace("TODO: title of the review", title)
        (root / target).write_text(text)
    (root / "CLAUDE.md").write_text("@AGENTS.md\n")
    for bib in ("seeds.bib", "references.bib"):
        if not (root / bib).exists():
            (root / bib).write_text(f"% {bib}: BibTeX entries" + (" of the seed papers (known-relevant)\n"
                                    if bib == "seeds.bib" else " of papers you already cite\n"))
    (root / "out").mkdir(exist_ok=True)
    print(f"created a review project in {root}/\n"
          f"next: write criteria.md, the queries in review.yaml and the seeds in seeds.bib,\n"
          f"      or open the folder with your coding agent and ask it to set up the review (AGENTS.md).")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="litreview", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"litreview {__version__}")
    ap.add_argument("--project", "-p", help="project folder (default: search upwards for review.yaml)")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    p = sub.add_parser("init", help="create a project from the templates")
    p.add_argument("directory")
    p.add_argument("--title")
    p.add_argument("--force", action="store_true")
    sub.add_parser("status", help="what is done, and the next command")
    p = sub.add_parser("search", help="keyword search")
    p.add_argument("--only", help="comma-separated query ids")
    sub.add_parser("snowball", help="backward/forward snowballing from the seeds")
    sub.add_parser("dedupe", help="merge and deduplicate, match against the bibliography")
    sub.add_parser("prescreen", help="automatic rules, ranking, screening sheet")
    sub.add_parser("collect", help="search + snowball + dedupe + prescreen")

    sp = sub.add_parser("screen", help="title/abstract screening").add_subparsers(dest="action", required=True)
    p = sp.add_parser("prepare", help="write batches and INSTRUCTIONS.md for the screening agent")
    p.add_argument("--size", type=int, help="papers per batch (default screening.batch_size)")
    p.add_argument("--tiers", help="comma-separated tiers, e.g. 1 (default: all)")
    p.add_argument("--limit", type=int, help="batch at most N papers (for a pilot)")
    p = sp.add_parser("jev", help="answer the pending batches with TypeSafe Jev")
    p.add_argument("--max-cost", type=float, help="stop after this many USD")
    p.add_argument("--workers", type=int)
    p.add_argument("--limit", type=int, help="at most N batches")
    p.add_argument("--model")
    p = sp.add_parser("smoke", help="one Jev request, to check the key and the questions")
    p.add_argument("--model")
    p = sp.add_parser("merge", help="validate decision files and apply them to the sheet")
    p.add_argument("--screened-by", help="value for screened_by (default: agent, or jev for Jev lines)")
    sp.add_parser("status", help="decision counts and pending batches")

    sub.add_parser("select", help="venue/citation selection of the includes")
    sub.add_parser("graph", help="citation graph, clusters, core set, recall check")
    p = sub.add_parser("fulltext", help="download PDFs and extract text")
    p.add_argument("--limit", type=int, help="download at most N new PDFs")

    ep = sub.add_parser("extract", help="data extraction").add_subparsers(dest="action", required=True)
    for name in ("prepare", "jev", "merge"):
        p = ep.add_parser(name)
        p.add_argument("--seeds", action="store_true", help="run on the seed papers (to check the extraction)")
        if name == "prepare":
            p.add_argument("--size", type=int)
        if name == "jev":
            p.add_argument("--max-cost", type=float)
            p.add_argument("--workers", type=int)
            p.add_argument("--model")

    sub.add_parser("stats", help="counts, PRISMA flow diagram, LaTeX macros")
    p = sub.add_parser("export", help="BibTeX or identifiers of the kept papers")
    p.add_argument("what", choices=["bib", "identifiers"])
    p.add_argument("--core", action="store_true", help="only the core set")
    p.add_argument("--human", action="store_true", help="only includes checked by a human")

    from . import cite
    cite.add_parser(sub)

    args = ap.parse_args(argv)
    load_env_file()
    if args.cmd == "cite":
        return cite.main(args)
    if args.cmd == "init":
        return init(args.directory, args.title, args.force)
    project = find_project(args.project)

    if args.cmd == "status":
        from . import status
        status.run(project)
    elif args.cmd in ("search", "collect"):
        from . import dedupe, prescreen, search, snowball
        search.run(project, args.only.split(",") if getattr(args, "only", None) else None)
        if args.cmd == "collect":
            snowball.run(project)
            dedupe.run(project)
            prescreen.run(project)
    elif args.cmd == "snowball":
        from . import snowball
        snowball.run(project)
    elif args.cmd == "dedupe":
        from . import dedupe
        dedupe.run(project)
    elif args.cmd == "prescreen":
        from . import prescreen
        prescreen.run(project)
    elif args.cmd == "screen":
        from . import screen
        if args.action == "prepare":
            screen.prepare(project, args.size, args.tiers.split(",") if args.tiers else None, args.limit)
        elif args.action == "jev":
            screen.run_jev(project, args.max_cost, args.workers, args.limit, args.model)
        elif args.action == "smoke":
            screen.smoke_jev(project, args.model)
        elif args.action == "merge":
            screen.merge(project, args.screened_by)
        else:
            screen.status(project)
    elif args.cmd == "select":
        from . import selection
        selection.run(project)
    elif args.cmd == "graph":
        from . import graph
        graph.run(project)
    elif args.cmd == "fulltext":
        from . import fulltext
        fulltext.run(project, args.limit)
    elif args.cmd == "extract":
        from . import extract
        if args.action == "prepare":
            extract.prepare(project, args.seeds, args.size)
        elif args.action == "jev":
            extract.run_jev(project, args.seeds, args.max_cost, args.workers, args.model)
        else:
            extract.merge(project, args.seeds)
    elif args.cmd == "stats":
        from . import stats
        stats.run(project)
    elif args.cmd == "export":
        from . import export
        export.run(project, args.what, args.core, args.human)


if __name__ == "__main__":
    main()
