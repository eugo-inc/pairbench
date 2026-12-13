---
description: "Whether a faster side gave the baseline's outputs, exact, within a tolerance or token by token, shown beside the speed, and what a failed check does."
---

# How does pairbench check that a faster side gave the same answers?

With the output check on, every round launch keeps its outputs, each subject's outputs are compared with each baseline's in the same round under a rule you choose, and a FASTER or BETTER case whose outputs did not agree becomes UNRESOLVED. The check is shown beside the speed in every report.

A side that is faster but answers differently has not done the same work as the baseline, so its speed says nothing about the change you meant to measure. The check is off by default; turn it on in the config:

```toml
[outputs]
rule = "numeric"
rel_tol = 1e-6
```

## The rules

| `outputs.rule` | The outputs agree when |
|---|---|
| `exact` | they are equal byte for byte |
| `numeric` | they read as numbers separated by white space, hold as many numbers, and each pair lies within the tolerance: `abs(a - b) <= max(rel_tol * max(abs(a), abs(b)), abs_tol)`, the rule of `math.isclose`. A NaN agrees with no number and an infinity only with the same infinity |
| `tokens` | they read as whole numbers separated by white space, such as token ids, and at least `min_share` of the first `positions` places hold the same number. A place one of them does not reach counts as a difference; without `positions`, every place of the longer one is compared |

Two outputs with the same bytes always agree, also where they do not read as the rule's numbers, and two whose bytes differ never agree under `exact`, also where they differ only in bytes that are not UTF-8. Outputs that do not read as the rule's numbers otherwise fail with the reason `outputs_unreadable`. A round where both outputs are empty, or under `numeric` or `tokens` hold no word, as when a workload under `source = "marked"` prints no marked line, compares nothing: it is not checked, and a pair none of whose rounds is checked is `not_checked`, never `agree`.

When two sides generate text freely, every place after the first difference follows a different text, so only the places before it compare like with like. To count later places too, feed the subject the baseline's tokens and compare the token it predicts at each place.

## Where the outputs come from

The outputs of a launch are read from its standard output, which every command, Python environment and image side writes to `stdout.txt` in its folder under `artifacts/`:

- `outputs.source = "stdout"` (the default) takes the whole standard output without the lines that start with `::pairbench::`, the values a workload prints for the [`lines` driver](../guides/lines.md), which change from launch to launch;
- `outputs.source = "marked"` takes the rest of each line that starts with `::pairbench-output::`, so a workload prints its answers on lines of their own:

```python
print("::pairbench-output::", " ".join(str(t) for t in tokens))
```

A serving side and a side made of result files keep no outputs, so a pair with one of them is not checked. The capture keeps the outputs of each round launch of the subjects, the baselines and their twins, up to 1 MiB of them as text and always their SHA-256; of larger outputs it keeps the hash alone, which the rule `exact` compares and the other rules cannot. The results never hold the outputs, only the check.

## Twins tell whether a side repeats

Every side with a twin runs twice in each round, so the check first compares each side with its own twin. A side whose outputs differ from its twin's in some round, such as one that samples, does not give the same outputs twice, and a difference from the baseline cannot be put down to the change you made: the pair is `not_repeatable`, with the note `outputs_not_repeatable`. Turn sampling off, or choose a rule or tolerance under which the side repeats.

## What a failed check does to a verdict

The check of each subject against each baseline has a `status`:

| `status` | When |
|---|---|
| `agree` | every round checked agreed |
| `disagree` | a round's outputs differ under the rule; the note `outputs_disagree` names how many rounds and the first |
| `not_repeatable` | the subject or the baseline differs from its own twin |
| `not_checked` | no round held outputs of both sides that the rule could compare; the note `outputs_not_checked` says so |

A comparison whose outcome is `better`, read FASTER or BETTER, keeps it only when the status is `agree`. Otherwise it is UNRESOLVED with the reason `outputs_disagree` (status `disagree`) or `outputs_not_checked` (the other two), so `--fail-on better` does not match it and a report never calls it faster. A loss, a tie and a case that only describes keep their outcome; the check is shown beside them. See [verdicts](verdicts.md#downgrades).

## In the results and the reports

Each comparison of `results.json` carries `outputs`: the `rule`, the `status`, `rounds_checked`, `rounds_agreed`, `first_round_differs`, `not_repeatable` and `check`, the check of the first round that differs or, when every round agreed, of the last one. `check` holds `passed`, `compared`, `agreed`, `share`, `first_difference`, `reason`, and for `numeric` the largest absolute and relative errors. A results document of a run with the check off has no `outputs` key, as before. See [results schema](../reference/results-schema.md). The check is part of version 2 of the results and of the capture, `pairbench/results/v2` and `pairbench/capture/v2`, which every run of 0.6.0 writes; 0.5.1 and earlier releases refuse such a file rather than read it without the check, as [versions of the formats](../reference/results-schema.md#versions-of-the-formats) says.

Captures whose output checks differ, on in one and off in another or with another rule, tolerance or source, are not pooled: `pairbench compare` refuses them with `E_POOL_OUTPUTS`.

The terminal and Markdown reports and the report page add an `outputs` column beside the verdict, such as `agree 16/16` or `DISAGREE 3/16`, and a sentence per pair under the table.

## Checking two files

`pairbench outputs BASELINE_FILE SUBJECT_FILE --rule RULE` runs the same check on two saved outputs, without a run, the bytes of the two files included, and exits 0 when they agree and 1 when they do not, also when both hold nothing to compare (the reason `nothing_to_compare`). `--source stdout` or `--source marked` reads each file as a run reads a launch's standard output. See [commands](../reference/commands.md#outputs).
