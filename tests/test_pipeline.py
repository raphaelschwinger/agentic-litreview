"""Offline tests: config, rules, stage B and the pipeline from merged records to the counts."""

from __future__ import annotations

import csv
import json
import textwrap

import pytest
import yaml

from litreview import cli, config, dedupe, prescreen, screen, stats
from litreview.common import BibIndex, read_bib, write_jsonl
from litreview.search import build_queries
from litreview.selection import match_venue

CFG = {
    "title": "Test review",
    "categories": {"PR": "pretrained representation", "PP": "pretrained policy"},
    "search": {"years": "2015-2026", "blocks": {"rl": '("reinforcement learning" | "RL")', "pre": "pretrain*"},
               "queries": {"main": "{pre} + {rl}"}},
    "prescreen": {"require": {"rl": r"reinforcement learning|\bRL\b", "pre": r"pre-?train"},
                  "exclude": {"llm": {"match": r"language model", "unless": r"robot"}},
                  "priority_score": 3.0},
    "screening": {"criteria": {"I1": "not RL", "I2": "no pretraining", "E1": "survey"},
                  "include_test": {"prior_data": {"question": "Pretrained on prior data?", "criterion": "I2"},
                                   "reuse": {"question": "Reused downstream?", "criterion": "I2"}},
                  "safety_net_title": "foundation model"},
}

SEEDS = textwrap.dedent("""\
    @inproceedings{nair2022r3m,
      title = {R3M: A Universal Visual Representation for Robot Manipulation},
      year = {2022},
      url = {https://arxiv.org/abs/2203.12601},
    }
    @article{old2010,
      title = {An Old Seed Paper on Reinforcement Learning Pretraining},
      year = {2010},
    }
""")


def rec(i, title, abstract="", year=2023, source="s2", **kw):
    r = {"s2_id": f"p{i}", "openalex_id": None, "title": title, "year": year, "venue": "", "doi": None,
         "arxiv": None, "citations": 10, "abstract": abstract, "fields": [], "source": source, "queries": ["main"]}
    r.update(kw)
    return r


@pytest.fixture
def project(tmp_path, monkeypatch):
    cli.main(["init", str(tmp_path / "rev"), "--title", "Test review"])
    root = tmp_path / "rev"
    (root / "review.yaml").write_text(yaml.safe_dump(CFG))
    (root / "seeds.bib").write_text(SEEDS)
    (root / "criteria.md").write_text("# Criteria\n\nInclude pretraining for RL.\n")
    monkeypatch.chdir(root)
    return config.find_project()


def test_build_queries():
    q = build_queries(CFG["search"])
    assert q == {"main": 'pretrain* + ("reinforcement learning" | "RL")'}
    with pytest.raises(SystemExit):
        build_queries({"queries": {"x": "{missing}"}})


def test_invalid_config(tmp_path):
    (tmp_path / "review.yaml").write_text(yaml.safe_dump({"prescreen": {"require": {"x": "("}},
                                                          "screening": {"backend": "gpt"}}))
    with pytest.raises(SystemExit) as e:
        config.load(tmp_path)
    assert "invalid regex" in str(e.value) and "backend" in str(e.value)


def test_read_bib_and_index(tmp_path):
    p = tmp_path / "a.bib"
    p.write_text(SEEDS)
    bib = read_bib(p)
    assert bib["nair2022r3m"]["arxiv"] == "2203.12601"
    idx = BibIndex(bib)
    assert idx.lookup({"arxiv": "2203.12601"}) == "nair2022r3m"
    assert idx.lookup({"title": "R3M: a universal visual representation for robot manipulation"}) == "nair2022r3m"
    assert idx.lookup({"title": "Something else entirely"}) is None


def test_rules(project):
    rules = prescreen.Rules(project)
    assert rules.check({"title": "Pretraining for reinforcement learning", "year": 2020}) is None
    assert rules.check({"title": "Pretraining for RL", "year": 2010}).startswith("year")
    assert rules.check({"title": "Reinforcement learning", "abstract": "no pre-phase", "year": 2020}).startswith("pre")
    assert rules.check({"title": "Pretrained language model RL", "abstract": "x", "year": 2020}).startswith("llm")
    assert rules.check({"title": "Pretrained language model RL for robots", "abstract": "x", "year": 2020}) is None
    # no abstract, but linked to two seeds and matching one require rule: rescued
    assert rules.check({"title": "Reinforcement learning", "year": 2020, "cites_seeds": ["a", "b"]}) is None


def test_derive(project):
    d = lambda dec, ans, crit="", title="": screen.derive(project, dec, "PR", crit, ans, title)[:2]  # noqa: E731
    assert d("exclude", {"prior_data": "yes", "reuse": "yes"}, "I1") == ("exclude", "I1")
    assert d("include", {"prior_data": "yes", "reuse": "yes"}) == ("include", "")
    assert d("maybe", {"prior_data": "yes", "reuse": "yes"}) == ("include", "")
    assert d("include", {"prior_data": "yes", "reuse": "unclear"}) == ("maybe", "")
    assert d("include", {"prior_data": "no", "reuse": "yes"}) == ("exclude", "I2")
    assert d("include", {"prior_data": "yes", "reuse": "yes"}, "E1") == ("exclude", "E1")
    assert d("include", {"prior_data": "no", "reuse": "yes"}, title="A foundation model") == ("maybe", "")


def test_boilerplate():
    lines = [["S2:x", "include", "PR", "", "yes", "yes", "same note"]] * 8 + \
            [["S2:y", "include", "PR", "", "yes", "yes", f"note {i}"] for i in range(4)]
    assert screen.is_boilerplate(lines)
    assert not screen.is_boilerplate(lines[-4:])


def test_match_venue():
    venues = {"NeurIPS": {"dblp": ["conf/nips/"], "pattern": r"neural information processing|\bneurips\b"}}
    assert match_venue({"externalIds": {"DBLP": "conf/nips/X23"}}, venues)[0] == "NeurIPS"
    assert match_venue({"venue": "Neural Information Processing Systems"}, venues)[0] == "NeurIPS"
    assert match_venue({"venue": "NeurIPS Workshop on Robot Learning"}, venues) is None
    assert match_venue({"venue": "ICML"}, venues) is None


def test_pipeline(project):
    out = project.out
    search = [rec(1, "Masked visual pretraining for reinforcement learning", "We pretrain an encoder and do RL."),
              rec(2, "Pretraining policies for RL from videos", "Videos, then RL fine-tuning."),
              rec(3, "Image classification with transformers", "No control at all."),
              rec(4, "R3M: A Universal Visual Representation for Robot Manipulation",
                  "A representation pretrained on Ego4D for reinforcement learning.", arxiv="2203.12601")]
    search += [rec(10 + i, f"Pretrained thing number {i} for reinforcement learning", f"abstract {i} pretrain")
               for i in range(12)]
    snow = [rec(2, "Pretraining policies for RL from videos", "", source="snowball", cites_seeds=["nair2022r3m"],
                cited_by_seeds=[]),
            rec(5, "A pretrained foundation model for RL", "pretrain RL", source="snowball",
                cites_seeds=["nair2022r3m"], cited_by_seeds=[])]
    write_jsonl(out / "search.jsonl", search)
    write_jsonl(out / "snowball.jsonl", snow)
    dedupe.run(project)
    merged = [json.loads(line) for line in (out / "merged.jsonl").read_text().splitlines()]
    assert len(merged) == 17  # p2 merged; seed matched to the bib
    assert any(m["bib_key"] == "nair2022r3m" and m["seed"] for m in merged)

    prescreen.run(project)
    with project.sheet.open() as f:
        rows = list(csv.DictReader(f))
    ids = {r["id"] for r in rows}
    assert "S2:p3" not in ids and "S2:p4" not in ids and "S2:p1" in ids
    log = json.loads((out / "prescreen_log.json").read_text())
    assert log["seed_calibration"]["seeds_in_years"] == 1 and log["seed_calibration"]["kept_by_rules"] == 1

    screen.prepare(project, size=10, tiers=None, limit=None)
    batches = sorted((out / "screening").glob("batch-*.md"))
    assert len(batches) == 2
    instr = (out / "screening" / "INSTRUCTIONS.md").read_text()
    assert "<prior_data>" in instr and "Include pretraining for RL." in instr

    # the agent writes decisions for batch 1 (with tabs inside one note) and part of batch 2
    b1 = screen.parse_batch(batches[0].read_text())
    lines = []
    for k, rid in enumerate(b1):
        if k == 0:
            lines.append(f"{rid}\tinclude\tPR\t\tyes\tyes\tencoder on images\t-> frozen for RL")
        elif k == 1:
            lines.append(f"{rid}\tinclude\tPP/XX\t\tyes\tunclear\tvideo policy, reuse unclear")
        elif k == 2:
            lines.append(f"{rid}\tmaybe\tPP\t\tno\tyes\tno separate phase {k}")
        else:
            lines.append(f"{rid}\texclude\t\tI2\t\t\tnot pretraining {k}")
    (out / "screening" / "decisions-001.tsv").write_text("\n".join(lines) + "\nS2:unknown\tinclude\tPR\t\t\t\tx\n")
    summary = screen.merge(project)
    assert summary["applied"] == len(b1) and summary["unknown_id"] == 1
    with project.sheet.open() as f:
        by_id = {r["id"]: r for r in csv.DictReader(f)}
    assert by_id[b1[0]]["decision"] == "include" and by_id[b1[0]]["screened_by"] == "agent"
    assert "frozen for RL" in by_id[b1[0]]["note"]
    assert by_id[b1[1]]["decision"] == "maybe" and by_id[b1[1]]["category"] == "PP"
    assert by_id[b1[2]]["decision"] == "exclude" and by_id[b1[2]]["criterion"] == "I2"
    assert by_id[b1[2]]["first_pass"] == "maybe"
    assert [b for b, _, _ in screen.pending_batches(project)] == ["batch-002.md"]

    # a human decision survives a re-merge
    rows = list(by_id.values())
    rows[0]["decision"], rows[0]["screened_by"] = "exclude", "RS"
    with project.sheet.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    screen.merge(project)
    with project.sheet.open() as f:
        assert next(r for r in csv.DictReader(f) if r["id"] == rows[0]["id"])["decision"] == "exclude"

    # re-running prepare does not batch papers twice
    screen.prepare(project, size=10, tiers=None, limit=None)
    assert len(list((out / "screening").glob("batch-*.md"))) == 2

    c = stats.run(project)
    assert c["recall"]["seeds"] == 0 or c["recall"]["seeds"] == 2
    assert (out / "prisma.md").read_text().count("```") == 2


def test_status_runs(project, capsys):
    from litreview import status
    status.run(project)
    assert "next:" in capsys.readouterr().out
