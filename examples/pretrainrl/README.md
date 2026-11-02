# Example: Pretraining in Deep Reinforcement Learning: A Review

The configuration of the literature search behind the survey's Appendix A, ported from the paper's
original scripts (search date 2026-09-29). It is meant to be read alongside the
[blog post](../../README.md) and as a template for your own `review.yaml`.

| File | Contents |
|---|---|
| `review.yaml` | 8 queries (4 per category, 4 standalone), the pre-screen rules A1–A4, criteria I1–I5/E1–E5, the include test (`prior_data`, `reuse`), the venue/citation selection (criterion I6), and the extraction vocabulary (19 RL algorithms, 26 benchmarks, 14 data sources, 9 transfer modes) |
| `criteria.md` | The screening instructions given to the screener, verbatim |

Not included: `seeds.bib` (the 75 papers of the survey's method tables) and `seed_reference.csv`
(the table cells of those papers). In the paper repository they were derived from the LaTeX tables.

Results of that run:

| Step | Count |
|---|---:|
| Records (keyword search 4,289; backward 2,193; forward 40,074) | 45,869 |
| Unique after deduplication | 43,593 |
| Auto-excluded by A1–A4 | 27,379 |
| Screened by Jev (16,083 requests, $2.11, 13 min) | 16,083 |
| include / maybe / exclude | 2,861 / 867 / 12,355 |
| Kept by the venue/citation selection | 1,054 |
| Core set from the citation graph | 123 |
| Seeds found by keyword search / by search or snowballing | 41 / 75 (55 %) · 75 / 75 |
