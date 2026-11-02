"""Project configuration (review.yaml) and the file layout of a review project.

A project is a folder with a `review.yaml`. Every command finds it by walking up from the
current directory (or takes `--project DIR`). Paths in the config are relative to that folder;
all generated files go to `<project>/out/`.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

CONFIG_NAME = "review.yaml"

# Every key a project can set. review.yaml overrides these (deep merge).
DEFAULTS: dict = {
    "title": "Untitled review",
    "bib": "references.bib",
    "seeds": {"bib": "seeds.bib", "categories": {}},
    "categories": {},
    "search": {
        "years": "2015-2026",
        "fields_of_study": None,
        "openalex": False,
        "blocks": {},
        "queries": {},
    },
    "snowball": {"backward": True, "forward": True, "chunk": 5},
    "prescreen": {
        "year_min": None,
        "require": {},
        "exclude": {},
        "rescue_seed_links": 2,
        "priority_score": 7.0,
        "category_hints": {},
    },
    "screening": {
        "backend": "agent",
        "instructions": "criteria.md",
        "batch_size": 100,
        "criteria": {},
        "include_test": {},
        "category_none_criterion": None,
        "safety_net_title": None,
        "jev": {"model": "~typesafe/jev-latest", "workers": 8, "yes": 0.6, "no": 0.4,
                "min_category_confidence": 0.3},
    },
    "selection": {
        "enabled": False,
        "citations_per_year": 10,
        "consider_maybe": False,
        "venues": {},
    },
    "graph": {
        "core_target": 130,
        "global_top": 20,
        "min_cluster": 5,
        "resolution": 3.0,
        "early_cohort": 2020,
        "missing_min_cites": 10,
    },
    "fulltext": {"max_chars": 80_000, "interval": 3.0, "open_access": True},
    "extraction": {
        "backend": "agent",
        "batch_size": 10,
        "threshold": 0.8,
        "columns": {},
        "seed_reference": None,
    },
    "outputs": {"latex_macros": None, "user_agent": "agentic-litreview"},
}


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and out[k]:
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class ConfigError(SystemExit):
    pass


@dataclass
class Project:
    root: Path
    cfg: dict

    @property
    def out(self) -> Path:
        return self.root / "out"

    @property
    def cache_dir(self) -> Path:
        return self.out / "cache"

    @property
    def screen_dir(self) -> Path:
        return self.out / "screening"

    @property
    def extract_dir(self) -> Path:
        return self.out / "extraction"

    @property
    def sheet(self) -> Path:
        return self.out / "candidates.csv"

    def path(self, rel: str | None) -> Path | None:
        return None if not rel else (self.root / rel).resolve()

    def section(self, name: str) -> dict:
        return self.cfg[name]

    @property
    def categories(self) -> dict[str, str]:
        return self.cfg.get("categories") or {}

    @property
    def year_min(self) -> int | None:
        y = self.cfg["prescreen"].get("year_min")
        if y:
            return int(y)
        m = re.match(r"\s*(\d{4})", str(self.cfg["search"].get("years") or ""))
        return int(m.group(1)) if m else None


def load(root: Path) -> Project:
    path = root / CONFIG_NAME
    data = yaml.safe_load(path.read_text()) or {}
    cfg = deep_merge(DEFAULTS, data)
    validate(cfg)
    return Project(root=root.resolve(), cfg=cfg)


def find_project(explicit: str | None = None) -> Project:
    if explicit:
        root = Path(explicit)
        if not (root / CONFIG_NAME).exists():
            raise ConfigError(f"no {CONFIG_NAME} in {root}")
        return load(root)
    here = Path.cwd().resolve()
    for d in [here, *here.parents]:
        if (d / CONFIG_NAME).exists():
            return load(d)
    raise ConfigError(f"no {CONFIG_NAME} found in {here} or its parents; run `litreview init <dir>` "
                      f"or pass --project")


def validate(cfg: dict) -> None:
    """Fail early with a readable message on the mistakes that are easy to make."""
    errors = []
    for name in ("require", "exclude", "category_hints"):
        for rule, spec in (cfg["prescreen"].get(name) or {}).items():
            patterns = spec.values() if isinstance(spec, dict) else [spec]
            for p in patterns:
                if p:
                    try:
                        re.compile(p)
                    except re.error as e:
                        errors.append(f"prescreen.{name}.{rule}: invalid regex ({e})")
    for rule, spec in (cfg["prescreen"].get("exclude") or {}).items():
        if not isinstance(spec, dict) or "match" not in spec:
            errors.append(f"prescreen.exclude.{rule}: needs a `match` regex (and optionally `unless`)")
    backend = cfg["screening"]["backend"]
    if backend not in ("agent", "jev"):
        errors.append(f"screening.backend must be agent or jev, not {backend!r}")
    if cfg["extraction"]["backend"] not in ("agent", "jev"):
        errors.append("extraction.backend must be agent or jev")
    for key, q in (cfg["screening"].get("include_test") or {}).items():
        if not isinstance(q, dict) or "question" not in q:
            errors.append(f"screening.include_test.{key}: needs a `question`")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            errors.append(f"screening.include_test.{key}: use lowercase letters, digits and _ only")
    for col, spec in (cfg["extraction"].get("columns") or {}).items():
        if not isinstance(spec, dict) or "options" not in spec:
            errors.append(f"extraction.columns.{col}: needs `options`")
    if errors:
        raise ConfigError("review.yaml has problems:\n  " + "\n  ".join(errors))
