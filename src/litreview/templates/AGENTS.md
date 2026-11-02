# Literature review project: instructions for coding agents

This folder is a semi-systematic literature review run with
[agentic-litreview](https://github.com/raphaelschwinger/agentic-litreview). The `litreview` CLI does
everything that can be computed (search, snowballing, deduplication, rules, graph, counts). You,
the coding agent, do the reading: you screen batches of abstracts and fill extraction tables, and
you help the human set up and check the review. The human makes the final decisions.

Run `litreview status` first. It shows which steps are done and the next command.

## Ground rules

- **Never decide papers with a script, keyword rule or regular expression.** Every decision comes
  from reading that paper's title and abstract (or full text). `litreview screen merge` rejects
  files with boilerplate notes.
- Do not edit files in `out/` by hand, except: decision/answer files you were asked to write, and
  `out/candidates.csv` when the human asks you to record their decisions.
- Rows whose `screened_by` is a person's initials are human decisions. Never overwrite them.
- Do not change `criteria.md` or the rules in `review.yaml` silently once screening has started:
  the methods section must describe what was actually done. Propose changes, explain the effect,
  and rescreen if the human agrees.
- Keep API keys out of the repository. `S2_API_KEY` and `OPENROUTER_API_KEY` belong in
  `~/.config/litreview.env` (read by `litreview` on start) or in the shell environment, never in
  `review.yaml`, `AGENTS.md`, notes, commits or command lines you write into files. If the human
  pastes a key, offer to write it to `~/.config/litreview.env` and nowhere else.

## Set up a review (with the human)

1. Ask for the research question and scope, and for 10–80 **seed papers** the human knows are
   relevant. Put them into `seeds.bib` (BibTeX with DOI or arXiv URL). Papers already cited go into
   `references.bib`.
2. Draft `criteria.md` with the human: categories with well-known examples, inclusion (I…) and
   exclusion (E…) criteria, the near misses, and an include test of 2–4 yes/no questions. Mirror the
   codes in `review.yaml` (`categories`, `screening.criteria`, `screening.include_test`).
3. Draft the queries in `review.yaml` (`search.blocks`, `search.queries`). Prefer a few broad term
   groups over many narrow queries; snowballing finds what keywords miss.
4. Run `litreview search`, `litreview snowball`, `litreview dedupe`, `litreview prescreen`.
   Check the seed calibration that `prescreen` prints: if the rules lose seeds, loosen them.
   Look at a sample of `out/auto_excluded.csv` with the human.

## Screen (title and abstract)

1. `litreview screen prepare` writes `out/screening/batch-NNN.md` and `out/screening/INSTRUCTIONS.md`.
2. For each pending batch (`litreview screen status`), start **one subagent** with a small, fast model
   (e.g. Claude Haiku) and this prompt:

   > Read `out/screening/INSTRUCTIONS.md` and `out/screening/batch-NNN.md`. Decide every paper in the
   > batch as the instructions say and write `out/screening/decisions-NNN.tsv`. Do not read other
   > files and do not write scripts.

   Run several subagents in parallel (e.g. 5–10). A batch of 100 abstracts fits one subagent.
3. `litreview screen merge` validates the files and applies them. Fix or rerun the batches it
   reports (malformed lines, unknown ids, rejected files) and merge again.
4. Before screening everything, pilot 2–3 batches, show the human 20 random decisions, and refine
   `criteria.md` if needed (then delete the pilot decision files and screen again).

If the human prefers an API model, `screening.backend: jev` and `litreview screen jev` answer the same
batches with TypeSafe Jev on OpenRouter (about $0.013 per 100 papers).

## After screening

1. Optional `litreview select` (venue/citation selection, if enabled in review.yaml).
2. `litreview graph`: core set, clusters (`out/graph_clusters.md`) and the recall check
   (`out/graph_missing.csv`: papers the kept papers cite often but the search never found). Go
   through the `not found by the search` rows with the human.
3. **Human check.** The human checks every kept paper in `out/candidates.csv` (start with
   `core = yes`, cluster by cluster) and a random sample of excludes, corrects decisions in place and
   sets `screened_by` to their initials. You can prepare a summary per cluster or fetch PDFs, but the
   decision is theirs. Record sample size and agreement for the methods section.
4. Data extraction (if `extraction.columns` is set): `litreview fulltext`, then
   `litreview extract prepare --seeds` and the same subagent loop with `out/extraction/INSTRUCTIONS.md`.
   Compare with the human's own answers for the seeds (`extraction.seed_reference`) before
   extracting everything (`litreview extract prepare`, subagents, `litreview extract merge`).
5. `litreview stats` writes `out/prisma.md` (flow diagram), `out/prisma_counts.json` and, if set,
   LaTeX macros for the paper. `litreview export identifiers` lists DOIs/arXiv IDs for Zotero.

## Reporting

Describe in the methods section: databases and date, queries, seeds and snowballing, the automatic
rules and their seed calibration, the screening model(s) and instructions (`criteria.md` belongs in
the appendix or repository), the stage-B include test, the selection rule, the human check with its
sample and agreement, and the recall check. Say that an LLM screened the candidates and how its
decisions were checked.
