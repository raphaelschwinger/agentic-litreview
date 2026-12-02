"""Offline tests of the citation audit: extraction, bib comparison, judging validation, report."""

from __future__ import annotations

import json
import textwrap

import pytest

from litreview import cite
from litreview.common import read_jsonl, write_json

BIB = textwrap.dedent("""\
    % a comment line
    @inproceedings{agarwal2021precipice,
      title     = {Deep Reinforcement Learning at the Edge of the Statistical Precipice},
      author    = {Agarwal, Rishabh and Schwarzer, Max and Castro, Pablo Samuel and
                   Courville, Aaron C. and Bellemare, Marc G.},
      booktitle = {Advances in Neural Information Processing Systems (NeurIPS)},
      year      = {2021}
    }

    @article{huang2024open,
      title   = {Open {RL} Benchmark},
      author  = {Huang, Shengyi and Gallou{\\'e}dec, Quentin and others},
      journal = {arXiv preprint arXiv:2402.03046},
      year    = {2024}
    }

    @misc{hydra,
      title        = {Hydra -- A framework for configuring complex applications},
      author       = {Omry Yadan},
      howpublished = {\\url{https://github.com/facebookresearch/hydra}},
      url          = {https://github.com/facebookresearch/hydra},
      year         = {2019}
    }
    """)

TEX = textwrap.dedent("""\
    \\section{Introduction}\\label{sec:intro}
    RL is noisy \\citep[see][]{agarwal2021precipice, huang2024open}. % a comment \\citep{hydra}
    We configure runs with Hydra \\citet*{hydra}, e.g. for sweeps.
    Same sentence twice \\citep{agarwal2021precipice} and \\citep{agarwal2021precipice}.

    \\subsection{Tables}
    \\begin{tabular}{ll}
    A & \\citep{huang2024open} \\\\
    B & \\citep{agarwal2021precipice} \\\\
    \\end{tabular}
    """)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "references.bib").write_text(BIB)
    (tmp_path / "docs" / "p").mkdir(parents=True)
    (tmp_path / "docs" / "p" / "text.tex").write_text(TEX)
    (tmp_path / "citeaudit.yaml").write_text("tex: [docs/p/text.tex]\n")
    return cite.load_project(str(tmp_path))


def test_bib_parsing(project):
    bib = cite.read_bib_full(project.bib_path)
    assert list(bib) == ["agarwal2021precipice", "huang2024open", "hydra"]
    assert bib["huang2024open"]["arxiv"] == "2402.03046"
    assert cite.is_web(bib["hydra"]) and not cite.is_web(bib["huang2024open"])
    surnames, truncated = cite.bib_authors(bib["huang2024open"]["author"])
    assert surnames == ["huang", "gallouedec"] and truncated
    assert cite.bib_authors(bib["agarwal2021precipice"]["author"])[0][-1] == "bellemare"
    assert "a comment line" not in bib["agarwal2021precipice"]["raw"]


def test_extract(project):
    rows = cite.extract(project)
    keys = [r["key"] for r in rows]
    # the commented-out \citep{hydra} is ignored; the same key twice in one sentence counts once
    assert keys.count("hydra") == 1
    assert keys.count("agarwal2021precipice") == 3
    first = rows[0]
    assert first["section"] == "Introduction" and first["sentence"].startswith("RL is noisy")
    assert first["next"].startswith("We configure runs")
    table = [r for r in rows if r["subsection"] == "Tables"]
    assert [r["sentence"][:1] for r in table] == ["A", "B"]  # one segment per table row
    # cids depend on key + sentence only: stable across runs
    assert [r["cid"] for r in cite.extract(project)] == [r["cid"] for r in rows]


def test_cid_changes_only_for_edited_sentence(project):
    before = {r["cid"] for r in cite.extract(project)}
    tex = project.root / "docs" / "p" / "text.tex"
    tex.write_text(tex.read_text().replace("for sweeps", "for parameter sweeps"))
    after = {r["cid"] for r in cite.extract(project)}
    assert len(before - after) == 1 and len(after - before) == 1


def s2_record(**kw):
    p = {"paperId": "a" * 40, "title": "Deep Reinforcement Learning at the Edge of the Statistical Precipice",
         "year": 2021, "venue": "Neural Information Processing Systems",
         "publicationVenue": {"name": "Neural Information Processing Systems", "alternate_names": ["NeurIPS"]},
         "authors": ["Rishabh Agarwal", "Max Schwarzer", "P. S. Castro", "Aaron C. Courville", "Marc G. Bellemare"],
         "externalIds": {"ArXiv": "2108.13264"}}
    p.update(kw)
    return p


def test_compare(project):
    bib = cite.read_bib_full(project.bib_path)
    assert cite.compare(bib["agarwal2021precipice"], s2_record()) == []
    fs = cite.compare(bib["agarwal2021precipice"], s2_record(year=2022, authors=["Someone Else"]))
    fields = {(f["field"], f["severity"]) for f in fs}
    assert ("author", "error") in fields and ("year", "should-fix") in fields
    # a preprint that S2 lists at a venue
    fs = cite.compare(bib["huang2024open"], s2_record(title="Open RL Benchmark", year=2024,
                      authors=["Shengyi Huang", "Quentin Gallouédec", "Florian Felten"],
                      venue="ICML", publicationVenue={"name": "International Conference on Machine Learning"}))
    assert [f["field"] for f in fs] == ["venue"] and fs[0]["severity"] == "should-fix"


def decisions_fixture(project):
    rows = cite.extract(project)
    write_json(project.out / "resolved.json", {})
    write_json(project.out / "fulltext.json", {})
    batches = cite.judge_prepare(project, size=10)
    assert len(batches) == 1 and (project.judge_dir / "INSTRUCTIONS.md").exists()
    return rows


def answer(c, **kw):
    d = {"cid": c["cid"], "key": c["key"], "verdict": "fits", "confidence": "high", "claim": "c",
         "rationale": "r", "evidence": "e", "contradiction": {"status": "none", "details": ""},
         "alternatives": []}
    d.update(kw)
    return d


def test_judge_merge_validates(project):
    rows = decisions_fixture(project)
    dec = project.judge_dir / "decisions-001.json"
    # an invented alternative is rejected, so is an unacknowledged contradiction without details
    bad = [answer(rows[0], verdict="weak", alternatives=[{"s2_id": "f" * 40, "reason": "better"}]),
           answer(rows[1], contradiction={"status": "unacknowledged", "details": ""})]
    bad += [answer(c) for c in rows[2:]]
    dec.write_text(json.dumps(bad))
    assert cite.judge_merge(project) == {}
    assert dec.exists()
    # incomplete answers are rejected too
    dec.write_text(json.dumps([answer(c) for c in rows[:-1]]))
    assert cite.judge_merge(project) == {}
    # once the alternative is known (search/lookup registered it), the file merges
    cite.register_papers(project, [{"paperId": "f" * 40, "title": "Better paper"}])
    good = [answer(rows[0], verdict="weak", alternatives=[{"s2_id": "f" * 40, "reason": "better"}]),
            answer(rows[1], contradiction={"status": "unacknowledged", "details": "we say X, they say Y"})]
    good += [answer(c) for c in rows[2:]]
    dec.write_text(json.dumps(good))
    judged = cite.judge_merge(project)
    assert len(judged) == len(rows) and judged[rows[0]["cid"]]["alternatives"][0]["title"] == "Better paper"
    assert not dec.exists() and cite.pending(project) == []
    assert cite.judge_prepare(project) == []  # nothing left to judge

    # report renders verdicts, contradictions and action items
    write_json(project.out / "bib-check.json", {})
    write_json(project.out / "keys.json", {})
    text = cite.report(project).read_text()
    assert "Unacknowledged contradictions (1)" in text and "Weak fit (1)" in text
    assert "{cite:t}`agarwal2021precipice`" in text


def test_fulltext_change_reopens_judgement(project):
    rows = decisions_fixture(project)
    (project.judge_dir / "decisions-001.json").write_text(json.dumps([answer(c) for c in rows]))
    cite.judge_merge(project)
    assert cite.pending(project) == []
    write_json(project.out / "fulltext.json", {"hydra": {"status": "ok", "sha": "abc"}})
    assert {c["key"] for c in cite.pending(project)} == {"hydra"}


def test_zotero_todo_and_record(project):
    cite.extract(project)
    write_json(project.out / "resolved.json", {"agarwal2021precipice": {"s2": s2_record()}})
    todo = {t["key"]: t for t in cite.zotero_todo(project)}
    assert todo["agarwal2021precipice"]["source"] == "https://arxiv.org/abs/2108.13264"
    assert todo["hydra"]["source_type"] == "bibtex"
    cite.zotero_record(project, "hydra", "ABCD1234", "missing")
    assert "hydra" not in {t["key"] for t in cite.zotero_todo(project)}


def test_load_s2_key_reads_only_the_key(tmp_path, monkeypatch):
    monkeypatch.delenv("S2_API_KEY", raising=False)
    monkeypatch.delenv("OTHER_SECRET", raising=False)
    (tmp_path / ".env").write_text("OTHER_SECRET=x\n# comment\nSEMANTIC_SCHOLAR_API=abc\n")
    (tmp_path / "paper").mkdir()
    cite.load_s2_key(tmp_path / "paper")
    import os
    assert os.environ["S2_API_KEY"] == "abc" and "OTHER_SECRET" not in os.environ
    monkeypatch.delenv("S2_API_KEY")


def test_known_papers_file(project):
    cite.register_papers(project, [{"paperId": "x" * 40, "title": "T"}, {"title": "no id"}])
    assert [r["paperId"] for r in read_jsonl(project.out / "known_papers.jsonl")] == ["x" * 40]


def test_bib_verified_downgrades_findings(project, monkeypatch):
    monkeypatch.setattr(cite, "dblp_bibtex", lambda *a: (None, None))  # stay offline
    cite.extract(project)
    bib = cite.read_bib_full(project.bib_path)
    rec = s2_record(authors=["Max Schwarzer", "Rishabh Agarwal", "P. S. Castro", "Aaron C. Courville",
                             "Marc G. Bellemare"])
    write_json(project.out / "resolved.json", {"agarwal2021precipice": {
        "hash": bib["agarwal2021precipice"]["hash"], "kind": "paper", "status": "resolved", "s2": rec}})
    assert cite.verify(project)["agarwal2021precipice"]["status"] == "should-fix"
    project.cfg["bib_verified"] = {"agarwal2021precipice": "order checked on the NeurIPS page"}
    rep = cite.verify(project)["agarwal2021precipice"]
    assert rep["status"] == "verified" and all(f["severity"] == "cosmetic" for f in rep["findings"])
