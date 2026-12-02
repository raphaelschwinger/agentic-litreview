# Judging citations

You audit the citations of a paper. Each batch file (`judge/batch-NNN.md`) lists a few bibliography
entries. Each entry comes with its Semantic Scholar record and abstract, the path to its full text
(when one could be downloaded), and every sentence of the paper that cites it, each with a `cid`.

For **every `cid` in your batch**, decide whether the citation is a fitting one. Write one JSON list
to the decisions file the batch names. The tools you need run from `{ROOT}`:

```bash
litreview cite search "query words" [--year 2015-] [--limit 10]   # Semantic Scholar relevance search
litreview cite lookup <S2 id | ARXIV:2101.00001 | DOI:10....>      # one paper, with abstract
litreview cite refs <S2 id> [--citations]                         # what it cites / who cites it
```

## Reading efficiently

Full texts are long (up to 150k characters). Don't read them whole. Search the full-text file
for the terms of each citing sentence (method names, numbers, the claim's key words). Then read
the matching regions with an offset and limit, plus the abstract and introduction (the first
~300 lines). Do the same in our paper: search the `.tex` files for the citation key and the
topic, and read those regions.

## How to judge

1. **Read the cited paper.** Open the full-text file and find the passages that bear on each
   citing sentence. Read the abstract only when there is no full text, and then set confidence to
   `medium` at most.
2. **Name the claim.** Say in one line what the sentence uses this reference for: a definition, an
   empirical finding, a method, a number, a tool, a benchmark, or a general pointer.
3. **Give a verdict.**
   - `fits`: the reference directly supports the claim, and it is a reasonable reference to choose
     (the original source, or a standard one).
   - `partial`: it supports only part of the claim, supports a weaker version of it, or the
     sentence stretches it (for example, it generalises from one domain to all).
   - `weak`: the connection is loose. The paper mentions the topic but does not show what the
     sentence attributes to it, or a clearly better source exists.
   - `wrong-source`: the reference does not support the claim, says something else, or is the
     wrong paper.
4. **Give evidence.** Quote a short passage (at most 25 words) or name the section, table or figure
   of the cited paper that supports the claim. Or say that you could not find support.
5. **Check for contradictions with our paper.** Read our paper's text (the `.tex` files named at the
   top of the batch). Search them for everything said about this reference and its topic: reported
   numbers, settings, conclusions, and our own results on the same question. Then compare with what
   the reference reports.
   - `none`: nothing in our paper conflicts with the reference.
   - `acknowledged`: our paper says or finds something that conflicts with the reference, and it
     states the difference explicitly (for example "unlike X, we find …" or "X reports …, we
     measure …, because …").
   - `unacknowledged`: our paper conflicts with the reference, and does not discuss it. Examples:
     we report a number for their method that differs from theirs; we attribute a setting or a
     conclusion to them that they don't make; our results contradict their finding and we don't say
     so.

   For anything other than `none`, `details` must say what each side says, with section and line
   (ours: `file:line`; theirs: the section or table).
6. **Look for alternatives** when the verdict is `partial`, `weak` or `wrong-source`, or when a
   clearly better source exists for a `fits`. Look for the original source of the claim
   (`cite refs <id>` on the cited paper often shows where it got the claim), a peer-reviewed
   version of a preprint, a more canonical or more direct paper, or a survey when the sentence
   makes a broad claim.
   - **Only list papers that a `cite search`, `cite lookup` or `cite refs` call printed in this
     session.** Use their S2 id (the 40-character hex id at the start of each line). Never list a
     paper from memory: `judge merge` rejects ids that no command returned.
   - Give each alternative a one-line `reason`.
   - If you looked and found nothing better for a `weak` or `wrong-source` verdict, fill
     `no_alternative_reason` instead.
7. **Software, documentation and code entries:** judge whether a web reference is the right kind of
   source. If the sentence makes a scientific claim, a paper may be needed. For a tool or a
   codebase, the repository or the documentation is the right source.

Be critical but fair. A short pointer such as "deep RL methods \citep{a,b,c}" fits if the paper is
a reasonable example. Don't demand the single best paper for a passing mention.

## Output format

`decisions-NNN.json` is a JSON list with one object per `cid`:

```json
[
  {
    "cid": "3f2a9c1b7d0e",
    "key": "agarwal2021precipice",
    "verdict": "fits",
    "confidence": "high",
    "claim": "IQM with stratified bootstrap CIs as the recommended aggregate for few-run evaluation",
    "rationale": "The paper proposes exactly this protocol and argues against mean/median with point estimates.",
    "evidence": "Sec. 4: 'we recommend ... interquartile mean (IQM) ... stratified bootstrap confidence intervals'",
    "contradiction": {"status": "none", "details": ""},
    "alternatives": [],
    "no_alternative_reason": ""
  }
]
```

- `verdict`: `fits` | `partial` | `weak` | `wrong-source`
- `confidence`: `high` | `medium` | `low`
- `contradiction.status`: `none` | `acknowledged` | `unacknowledged`
- `alternatives`: `[{"s2_id": "...", "title": "...", "reason": "..."}]`

Write valid JSON, and answer every `cid` in the batch. Then stop. Do not edit any other file. The
orchestrator runs `litreview cite judge merge`.
