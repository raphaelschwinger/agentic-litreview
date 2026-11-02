# Agent notes (developing agentic-litreview)

This repository is the `litreview` CLI. Instructions for agents that *use* it in a review project
are in [`src/litreview/templates/AGENTS.md`](src/litreview/templates/AGENTS.md), which
`litreview init` copies into every project.

- Layout: `src/litreview/<step>.py`, one module per pipeline step, each with a `run(project, …)`;
  `cli.py` wires them up; `config.py` holds `DEFAULTS` (every config key) and validation.
- Project-specific knowledge belongs in `review.yaml` / `criteria.md`, never in the code. If a step
  needs a new knob, add it to `DEFAULTS`, the template `review.yaml`, and the README.
- Both screening backends must write the same decision-file format; `screen.merge`/`screen.derive`
  is the single place where decisions are computed.
- Never overwrite human decisions (`screened_by` other than `agent`/`jev`).
- All network access goes through `common.Client` (cached in `out/cache/`, rate-limited).
- Tests are offline: `uv run pytest`. Lint: `uvx ruff check src tests`.
- No AI attribution lines (`Co-Authored-By`, "Generated with") in commits or PRs.
