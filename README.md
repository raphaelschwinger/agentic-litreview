# agentic-litreview

Semi-systematic literature reviews with a coding agent. The `litreview` CLI does everything that
can be computed: keyword search, snowballing, deduplication, rule-based pre-screening, citation
graph and counts. Your coding agent (Claude Code, Codex, Cursor, …) does the reading: it screens
batches of abstracts and fills extraction tables, in files that the CLI checks and merges. You make
the final decisions and write the review.

It grew out of the literature search for the survey *Pretraining in Deep Reinforcement Learning: A
Review*: 43,593 unique records, 16,083 screened candidates, 1,054 papers for the human check. The
configuration of that search is in [`examples/pretrainrl/`](examples/pretrainrl/).

```
review.yaml ─► search ──┐
seeds.bib ──► snowball ─┴► dedupe ─► prescreen ─► candidates.csv
                                     (rules)          │
          criteria.md ─► screen prepare ─► batch-NNN.md ─► your agent / Jev ─► decisions-NNN.tsv
                                                      │
                          screen merge (stage B) ◄────┘
                                │
               select (optional) ─► graph (core set, recall check) ─► human check
                                │
              fulltext ─► extract (agent / Jev) ─► extraction.csv     stats ─► prisma.md, LaTeX macros
```

## Install

Requires [uv](https://docs.astral.sh/uv/) and Python ≥ 3.10.

```bash
uv tool install git+https://github.com/raphaelschwinger/agentic-litreview
litreview --help
```

For development: `git clone …; cd agentic-litreview; uv sync; uv run litreview --help; uv run pytest`.

Optional environment variables:

| Variable | Effect |
|---|---|
| `S2_API_KEY` | Semantic Scholar API key ([request one](https://www.semanticscholar.org/product/api), free; 1 request/s). Without it, requests share the anonymous pool, get HTTP 429 often and are retried with back-off: it works, but snowballing can take hours. |
| `OPENROUTER_API_KEY` | Only for the optional Jev backend. |
| `OPENALEX_API_KEY` | Only if `search.openalex: true`. |

**Keep API keys out of git.** Put them into `~/.config/litreview.env`, which `litreview` reads
on every start (variables already set in your shell take precedence):

```bash
mkdir -p ~/.config && cat >> ~/.config/litreview.env <<'EOF'
S2_API_KEY=s2k-...
OPENROUTER_API_KEY=sk-or-...
EOF
chmod 600 ~/.config/litreview.env
```

A Semantic Scholar key allows 1 request per second across all endpoints; the client spaces
requests 1.1 s apart with a key and 1.5 s without, and backs off on HTTP 429. The key makes a large
difference for snowballing: in a test with one seed it took 3 s with the key and more than 10
minutes in the shared anonymous pool. Project folders created by `litreview init` ignore `.env`
and `.envrc` files in git.

All API responses are cached in `out/cache/`, so every step can be rerun cheaply.

## Quick start

```bash
litreview init my-review --title "World models for robot learning: a review"
cd my-review
# write criteria.md, the queries in review.yaml, the seed papers in seeds.bib
# (or open the folder with your coding agent: AGENTS.md tells it how to help)
litreview collect             # search + snowball + dedupe + prescreen
litreview screen prepare      # batches for the screening agent
```

Then tell your coding agent:

> Screen the pending batches: for each `out/screening/batch-NNN.md` start one subagent with a small
> model that reads `out/screening/INSTRUCTIONS.md` and the batch and writes
> `out/screening/decisions-NNN.tsv`. Run up to 8 in parallel.

```bash
litreview screen merge        # validate and apply; stage B derives the final decisions
litreview graph               # core set, clusters, recall check
# check the kept papers in out/candidates.csv; set screened_by to your initials
litreview stats               # out/prisma.md with a flow diagram, counts, LaTeX macros
litreview status              # at any time: what is done, what is next
```

## Project layout

`litreview init` creates:

| File | Purpose |
|---|---|
| `review.yaml` | Everything project-specific: queries, rules, criteria codes, include test, venues, extraction vocabulary |
| `criteria.md` | Screening instructions for the agent (scope, categories with examples, criteria, near misses) |
| `seeds.bib` | Seed papers: known-relevant papers for snowballing and recall checks |
| `references.bib` | Papers you already cite; they are not screened again |
| `AGENTS.md`, `CLAUDE.md` | How a coding agent helps with this review |
| `out/` | Everything generated. `out/candidates.csv` is the screening sheet |

## Commands

| Command | What it does | Main outputs |
|---|---|---|
| `search` | Semantic Scholar bulk search per query (and OpenAlex if enabled) | `out/search.jsonl`, `out/search_log.json` |
| `snowball` | Resolves the seeds, fetches their references and citations | `out/seeds.json`, `out/snowball.jsonl` |
| `dedupe` | Merges records (IDs, DOI, arXiv, title, bibliography match) | `out/merged.jsonl` |
| `prescreen` | Regex rules, seed calibration, score and tiers | `out/candidates.csv`, `out/auto_excluded.csv` |
| `screen prepare` | Batches of unscreened candidates + agent instructions | `out/screening/batch-NNN.md`, `INSTRUCTIONS.md` |
| `screen jev` | Optional: answers the batches with TypeSafe Jev | `out/screening/decisions-NNN.tsv` |
| `screen merge` | Validates decision files, applies stage B, never overwrites human decisions | `out/candidates.csv` |
| `select` | Optional venue/citation criterion on the includes | columns `selection`, `selection_note` |
| `graph` | Citation graph among kept papers, clusters, core set, missing-paper check | `out/graph_*.csv`, `out/graph_clusters.md` |
| `fulltext` | PDFs from arXiv or open access, text extraction | `out/fulltext/` |
| `extract prepare/jev/merge` | Data extraction table with a fixed vocabulary; `--seeds` to check it first | `out/extraction.csv` |
| `stats` | Counts, recall on the seeds, Mermaid flow diagram, LaTeX macros | `out/prisma.md`, `out/prisma_counts.json` |
| `export bib/identifiers` | BibTeX, or DOIs/arXiv IDs for Zotero's "Add Item by Identifier" | `out/kept.bib`, `out/kept_identifiers.txt` |

## How screening works

Each paper gets one line in a decision file:

```
<id>  <decision>  <category>  <criterion>  <test_1> … <test_n>  <note>
```

`decision` is the first pass (include / maybe / exclude). The `test_*` columns answer the **include
test**, 2–4 yes/no questions from `screening.include_test` that every include must pass (e.g. *Is
something pretrained on prior data in a separate phase?*). `screen merge` keeps the first pass in
`first_pass` and derives the final decision strictly (**stage B**):

- an exclusion is never overruled;
- an E-criterion or a category `none` → exclude;
- any `no` → exclude with that question's criterion;
- any `unclear` → maybe; all `yes` → include.

In the PretrainRL search this second stage removed 759 of 4,487 first-pass includes and maybes.
A first-pass *include* is not enough because LLM screeners are generous with papers that sound on-topic.

Two backends write the same files:

- **agent** (default): your coding agent's subagents read `INSTRUCTIONS.md` and one batch each.
  Uses your agent subscription, no API key. `merge` rejects files in which one note is repeated for
  most includes (a sign that decisions were scripted instead of read).
- **jev**: [TypeSafe Jev](https://openrouter.ai) on OpenRouter, a decisions model that answers typed
  questions (choice / yes-no with probabilities) instead of writing text. One request per paper;
  16,083 papers cost $2.11 and took 13 minutes. Set `screening.backend: jev`, export
  `OPENROUTER_API_KEY`, check with `litreview screen smoke`, run `litreview screen jev`.

Rows whose `screened_by` is not `agent`/`jev` (e.g. your initials) are human decisions and are
never overwritten by `merge`.

## Configuration

See the commented template [`src/litreview/templates/review.yaml`](src/litreview/templates/review.yaml)
and the full example [`examples/pretrainrl/review.yaml`](examples/pretrainrl/review.yaml). The most
important sections:

- `search.blocks` / `search.queries`: term groups and queries in Semantic Scholar bulk syntax
  (`+` AND, `|` OR, `"…"` phrase, `word*` prefix). `{name}` inserts a block.
- `prescreen.require` / `prescreen.exclude`: conservative regexes. `prescreen` reports how many
  seeds pass; keep that above ~95 %.
- `screening.criteria`, `screening.include_test`, `categories`: the codes used in decision files.
- `selection.venues`: `{label: {dblp: [prefixes], pattern: regex}}`.
- `extraction.columns`: `{column: {question: "… {option} …", options: {key: {label, meaning}}}}`.

## Citation audit of a paper

`litreview cite` checks the references of a paper you are writing. It does not need a review
project. Run it in the paper repository (the folder with `references.bib`; an optional
`citeaudit.yaml` sets the `.tex` files, the output folder, the report path and the Zotero
collection):

```bash
litreview cite all            # extract \cite sentences, resolve on S2, verify the bib, PDFs, judge batches, report
litreview cite zotero-todo    # entries still to file in Zotero (your agent files them with the Zotero MCP,
litreview cite zotero-record KEY ITEM [--pdf missing]   #   then records each one)
# your agent: one subagent per citeaudit/judge/batch-NNN.md, following judge/INSTRUCTIONS.md
litreview cite judge merge    # validate and keep the judgements
litreview cite report         # notes/citation-audit.md
```

| Output (`citeaudit/`) | What it is |
|---|---|
| `citations.jsonl` | every citing sentence, with a `cid` = hash of key + sentence |
| `resolved.json` | bib entry → Semantic Scholar record (arXiv/DOI id, then title match); software entries get a URL check |
| `bib-report.md`, `bib-fixes.bib` | field-by-field differences to S2 (title, authors, year, venue, published version of a preprint, DOI) and proposed replacements from DBLP |
| `fulltext.json`, `fulltext/`, `pdfs/` | arXiv or open-access PDFs and their text |
| `zotero.json` | bib key → Zotero item |
| `judgements.json` | per `cid`: verdict (`fits`/`partial`/`weak`/`wrong-source`), claim, rationale, evidence, contradictions with the paper (`none`/`acknowledged`/`unacknowledged`), alternatives |

Everything is cached. A judgement is kept until its sentence or the cited paper's full text changes,
so a re-run after an edit judges only the edited sentences. Alternatives must be S2 ids that
`cite search`, `cite lookup` or `cite refs` returned, so the judging agent cannot invent papers.
Requests share one rate limit across processes, so parallel agents can use the same key. The
Semantic Scholar key comes from the nearest `.env` (`S2_API_KEY` or `SEMANTIC_SCHOLAR_API`; no
other variable is read), else from `~/.config/litreview.env`.

## Limitations

- Semantic Scholar is the only required source. Its coverage is good for computer science and
  weaker elsewhere; enable OpenAlex for other fields.
- Snowballing is one iteration. Forward citations are capped at 9,999 per seed by the API.
- LLM screening is not a substitute for reading. Treat its includes as a ranked candidate list,
  check every kept paper yourself, and report a sample of excludes with the agreement.
- The venue/citation selection removes recent and niche work by design. Report it as an explicit
  criterion.
