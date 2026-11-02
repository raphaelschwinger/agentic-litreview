# Screening instructions: "TODO: title of the review"

You screen candidate papers for a review on **TODO: one-sentence scope**. For each candidate,
decide **include**, **maybe** or **exclude** from its title and abstract.

## Categories

<!-- The same codes as `categories` in review.yaml, with 2-3 typical examples each. Examples
     matter more than definitions: name well-known papers the screener may recognise. -->

| Code | What it covers | Typical examples |
|---|---|---|
| **A** | TODO | TODO |

## Inclusion criteria (all must hold)

- **I1** TODO
- **I2** TODO
- **I3** English, published TODO–TODO.

## Exclusion criteria (any one excludes)

- **E1** Surveys, reviews, position papers, tutorials.
- **E2** TODO

Other common exclusion reasons, with the closest criterion code:
- TODO: the near misses you saw while reading the seed papers' related work → `I2`.

## The include test

Being about the topic is **not enough**. A paper is an include only if every question of the include
test (review.yaml `screening.include_test`) can be answered with *yes* from the title and abstract.
Typical excludes that look similar but fail the test:
- TODO

## Decisions

- **include**: clearly satisfies all inclusion criteria and no exclusion criterion applies.
- **maybe**: plausible but unclear from the available text. Use it for genuine uncertainty, not as a default.
- **exclude**: clearly violates at least one criterion. Give the most specific criterion code.

Be inclusive at the margin: between include and maybe, choose maybe; between maybe and exclude on a
paper that could be in scope, choose maybe. But most candidates are clearly out of scope and should be
excluded confidently.
