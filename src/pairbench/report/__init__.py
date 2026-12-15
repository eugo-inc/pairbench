# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Reports of a results document: what the terminal and the markdown report share.

A report reads a ``Results`` document and, when it is given one, the
diagnostics document. It never reads a capture and computes no number: every
number comes from the documents and is turned into text by the forms of
``pairbench.results.figures``. Of the findings it shows only those made from
resource figures and counters, so no report of this package prints a
function name or a shared-object name.

This module holds the view both reports are drawn from: the tables (one per
subject against the baseline), the plain words of every reason, and the
facts of the footer that is always printed. The footer of a serving run also
says how often its round count catches a real difference, from the simulated
error rates the package carries (``pairbench.report.odds``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from pairbench.model import (
    BESIDE_IDLE,
    FILE_DIAGNOSTICS,
    KIND_SERVE,
    METRIC_ENERGY_J,
    METRIC_MEAN_POWER_W,
    METRIC_TOKENS_PER_JOULE,
    NOTE_BESIDE_SIGN_FLIPPED,
    NOTE_LAUNCH_COST_SHARE,
    NOTE_MOST_ROUNDS_DISTURBED,
    NOTE_TEAM_FULL_WIDTH,
    NOTE_TEAM_PINNED_UNDER_LOAD,
    REASON_TOO_FAR_APART,
    RES_PREFIX,
    STARTUP_PREFIX,
    STRICT,
    BesideCell,
    Case,
    Comparison,
    Degraded,
    Diagnostics,
    Finding,
    MachineLoad,
    Results,
    RuleInfo,
    TeamSummary,
    case_matches,
    driver_text,
    grades_raw_p,
    raw_p_note,
    too_far_apart_words,
    verdict_word,
)
from pairbench.report.odds import odds_line, sentence
from pairbench.results.figures import (
    bar_text,
    change_text,
    floor_or,
    floor_text,
    median_text,
    p_text,
    ratio_text,
    writable_percent,
)

# What a cell shows when the document holds no number for it.
NONE_SHOWN = "-"
# The mark beside a corrected p-value; the footer says what it means.
STAR = "*"
# The footer sentence when a shown row is secondary and so has no star.
SECONDARY_P_FACT = "A p-value without a star is uncorrected: the case is secondary."

# Every reason of a comparison in plain words.
REASON_WORDS: Mapping[str, str] = {
    "inside_noise": "the difference is significant but lies inside the noise",
    "not_significant": "the difference lies outside the noise but is not significant",
    "order_unbalanced": "one side ran first more than three times as often as the other",
    "sensitive_to_disturbed_rounds": "the outcome changes when disturbed rounds are set aside",
    "outputs_disagree": "faster or better, but the outputs differ from the baseline's",
    "outputs_not_checked": "faster or better, but the outputs could not be checked",
    "positive_control_failed": "the positive control failed, so no verdict of this run holds",
    "nonpositive_value": "a value of zero or less was recorded",
    "too_far_apart": (
        "the values are too far apart for a figure made from them to be a finite number"
    ),
    "single_measurement": "one measurement, no p-value",
    "order_not_recorded": "the order the sides ran in was not recorded",
    "too_few_rounds": "too few paired rounds for a verdict",
    "no_floor": "neither side has a twin, so there is no noise floor",
    "one_sided_floor": "only one side has a twin, so the noise floor is one-sided",
    "zero_floor": "a noise floor is exactly zero",
    "side_failed": "a side failed on its own account",
    "more_than_one_node": "the sides did not all run on one node",
}

# Why the comparison without disturbed rounds was not computed, in plain words.
NOT_COMPUTED_WORDS: Mapping[str, str] = {
    "too_few_rounds": "too few rounds would remain",
    "too_many_disturbed": "more than half of the rounds are disturbed",
}

# The labels of the identity a results document shows for a side.
IDENTITY_LABELS: Mapping[str, str] = {
    "image_id": "image ID",
    "digests": "digests",
    "platform": "platform",
    "python_version": "Python",
    "packages_sha256": "packages",
    "executable_sha256": "executable",
    "argv_sha256": "command",
    "args_sha256": "arguments",
    "files_sha256": "files",
    "identify_sha256": "identify output",
}

# How the positive control doubled the work, in plain words.
VIA_WORDS: Mapping[str, str] = {
    "repeat": "the work run twice in one start",
    "factor": "the work asked to double itself",
}

# The label of a case whose values cover the GPU alone, and of a start-up case.
ENERGY_LABEL = "GPU-only power"
WARM_START_LABEL = "warm start"
# The metrics of the energy cases: a case is one of them alone or under a load level.
ENERGY_METRICS = (METRIC_ENERGY_J, METRIC_MEAN_POWER_W, METRIC_TOKENS_PER_JOULE)


def reason_words(reason: str) -> str:
    """Return a reason of a comparison in plain words."""
    return REASON_WORDS.get(reason, reason.replace("_", " "))


def case_label(case: str) -> str:
    """Return a case id as a report shows it, with the label it carries.

    An energy case, ``energy_j[gpu]``, ``mean_power_w[gpu]`` or
    ``tokens_per_joule[gpu]`` alone or under a load level, is labeled
    ``GPU-only power``; a start-up case of a serving side ``warm start``.
    Any other case is shown as it is, also one whose name holds ``[gpu]``.
    """
    if case.rpartition("/")[2] in ENERGY_METRICS:
        return f"{case} ({ENERGY_LABEL})"
    if case.startswith(STARTUP_PREFIX):
        return f"{case} ({WARM_START_LABEL})"
    return case


@dataclass(frozen=True)
class Row:
    """One row of a verdict table, every cell as text.

    ``outputs`` is the output check of the row's pair, or ``None`` when the
    check is off.
    """

    case: str
    subject: str
    baseline: str
    change: str
    noise: str
    p: str
    verdict: str
    outputs: str | None = None

    def cells(self) -> tuple[str, ...]:
        """The cells of the row in the order of ``Table.header``."""
        cells = (self.case, self.subject, self.baseline, self.change, self.noise, self.p)
        return (
            (*cells, self.verdict) if self.outputs is None else (*cells, self.outputs, self.verdict)
        )


@dataclass(frozen=True)
class Table:
    """The verdict table of one subject against the baseline."""

    subject: str
    baseline: str
    rows: tuple[Row, ...]

    @property
    def header(self) -> tuple[str, ...]:
        """The header of the table: an ``outputs`` column beside the verdict when a row has one."""
        head = ("case", self.subject, self.baseline, "change", "noise", "p")
        if any(row.outputs is not None for row in self.rows):
            return (*head, "outputs", "verdict")
        return (*head, "verdict")


def cases_of(results: Results) -> dict[str, Case]:
    """Return the case records of a results document by id."""
    return {case.id: case for case in results.cases}


def shown_comparisons(
    results: Results,
    *,
    cases: Sequence[str] = (),
    all_cases: bool = False,
) -> tuple[Comparison, ...]:
    """Return the comparisons a report shows, in the order of the document.

    Primary cases are shown, and secondary cases too with ``all_cases``.
    ``cases`` narrows that set to the case ids its patterns match. Neither
    changes what was tested: the family stays the one the document records.
    """
    return tuple(
        c
        for c in results.comparisons
        if (c.primary or all_cases) and (not cases or case_matches(c.case, cases))
    )


def _kind(case: Case | None) -> str:
    return case.kind if case is not None else "other"


def _median(value: float | None, case: Case | None) -> str:
    if value is None:
        return NONE_SHOWN
    return median_text(value, case.unit if case is not None else "")


def change_cell(comparison: Comparison, case: Case | None) -> str:
    """Return the change of a comparison in words: ``1.26x faster``, ``1.04x lower``."""
    if comparison.ratio is None:
        return NONE_SHOWN
    better = case.better if case is not None else "lower"
    return change_text(comparison.ratio, _kind(case), better=better)


def noise_cell(comparison: Comparison, *, verbose: bool = False) -> str:
    """Return the bar a gap must exceed, ``±1.8%``; verbose adds each side's own floor."""
    unit = comparison.floor.unit
    shown = writable_percent(comparison.bar, unit)
    bar = NONE_SHOWN if shown is None else bar_text(shown, unit)
    if not verbose:
        return bar
    floors = []
    for side, floor in (
        (comparison.subject, comparison.floor.subject),
        (comparison.baseline, comparison.floor.baseline),
    ):
        value = None if floor is None else writable_percent(floor.value, unit)
        floors.append(f"{side} {NONE_SHOWN if value is None else floor_text(value, unit)}")
    return f"{bar} ({', '.join(floors)})"


def graded_on_raw_p(results: Results) -> bool:
    """Whether the rule of the results grades every case on its uncorrected p-value."""
    return grades_raw_p(results.rule)


def p_cell(comparison: Comparison, *, raw: bool = False) -> str:
    """Return the p-value a row shows: the one the case was graded on.

    A primary case shows its corrected p-value with a star that points at
    the footer. A secondary case is graded with its uncorrected p-value and
    shows that one, without a star. Under a rule that grades every case on
    its uncorrected p-value (``raw``), every case shows that one, without a
    star.
    """
    if comparison.primary and not raw:
        if comparison.p_corrected is None:
            return NONE_SHOWN
        return f"{p_text(comparison.p_corrected)}{STAR}"
    return NONE_SHOWN if comparison.p_raw is None else p_text(comparison.p_raw)


def comparison_reason_words(comparison: Comparison) -> str:
    """Return the main reason of a comparison in plain words.

    Values too far apart for a finite ratio name the two medians when the
    comparison holds them (``pairbench.model.too_far_apart_words``).
    """
    reason = comparison.reason or ""
    if reason == REASON_TOO_FAR_APART:
        return too_far_apart_words(comparison)
    return reason_words(reason)


def outputs_cell(comparison: Comparison) -> str | None:
    """Return the output check of a comparison's pair, ``agree 12/12``, or ``None`` when off."""
    o = comparison.outputs
    if o is None:
        return None
    if o.status == "not_checked":
        return "not checked"
    if o.status == "not_repeatable":
        return f"not repeatable ({', '.join(o.not_repeatable)})"
    word = "agree" if o.status == "agree" else "DISAGREE"
    return f"{word} {o.rounds_agreed}/{o.rounds_checked}"


def outputs_facts(comparisons: Sequence[Comparison]) -> list[str]:
    """Return one sentence per pair whose outputs were checked: the rule and what it found."""
    facts: list[str] = []
    seen: set[tuple[str, str]] = set()
    for c in comparisons:
        o = c.outputs
        if o is None or (c.subject, c.baseline) in seen:
            continue
        seen.add((c.subject, c.baseline))
        where = f"Outputs of {c.subject} against {c.baseline} (rule {o.rule})"
        if o.status == "not_checked":
            facts.append(f"{where}: not checked, no round held outputs of both to compare.")
        elif o.status == "not_repeatable":
            facts.append(
                f"{where}: not judged, the outputs of {', '.join(o.not_repeatable)} differ from "
                "its own twin's."
            )
        elif o.status == "disagree":
            facts.append(
                f"{where}: differ in {o.rounds_checked - o.rounds_agreed} of {o.rounds_checked} "
                f"rounds checked, first in round {o.first_round_differs}."
            )
        else:
            facts.append(
                f"{where}: agree in {o.rounds_agreed} of {o.rounds_checked} rounds checked."
            )
    return facts


def verdict_cell(comparison: Comparison) -> str:
    """Return the verdict of a comparison, with its reason in plain words when it has one."""
    if comparison.reason is None:
        return comparison.verdict
    return f"{comparison.verdict} ({comparison_reason_words(comparison)})"


def row_of(
    comparison: Comparison, case: Case | None, *, verbose: bool = False, raw: bool = False
) -> Row:
    """Return the row of one comparison."""
    return Row(
        case=case_label(comparison.case),
        subject=_median(comparison.subject_median, case),
        baseline=_median(comparison.baseline_median, case),
        change=change_cell(comparison, case),
        noise=noise_cell(comparison, verbose=verbose),
        p=p_cell(comparison, raw=raw),
        verdict=verdict_cell(comparison),
        outputs=outputs_cell(comparison),
    )


def tables(
    results: Results, comparisons: Iterable[Comparison], *, verbose: bool = False
) -> tuple[Table, ...]:
    """Return one table per subject against the baseline, subjects in the order they appear."""
    cases = cases_of(results)
    raw = graded_on_raw_p(results)
    grouped: dict[tuple[str, str], list[Row]] = {}
    for comparison in comparisons:
        key = (comparison.subject, comparison.baseline)
        row = row_of(comparison, cases.get(comparison.case), verbose=verbose, raw=raw)
        grouped.setdefault(key, []).append(row)
    return tuple(
        Table(subject=subject, baseline=baseline, rows=tuple(rows))
        for (subject, baseline), rows in grouped.items()
    )


def baseline_names(results: Results) -> tuple[str, ...]:
    """Return the names of the baselines in the order they were compared with, else the sides
    whose role says so."""
    compared = tuple(dict.fromkeys(c.baseline for c in results.comparisons))
    if compared:
        return compared
    return tuple(side.name for side in results.sides if side.role == "baseline")


def baseline_name(results: Results) -> str | None:
    """Return the name of the baseline: the side whose role says so, else the one compared with."""
    for side in results.sides:
        if side.role == "baseline":
            return side.name
    for comparison in results.comparisons:
        return comparison.baseline
    return None


def rounds_fact(comparisons: Sequence[Comparison]) -> str:
    """Return the footer fact that names the test and the number of paired rounds."""
    counts = sorted({c.n_rounds for c in comparisons})
    if not counts:
        return "Exact two-sided sign test; no comparison to show."
    if len(counts) == 1:
        rounds = "1 paired round" if counts[0] == 1 else f"{counts[0]} paired rounds"
    else:
        rounds = f"{counts[0]} to {counts[-1]} paired rounds"
    return f"Exact two-sided sign test over {rounds}."


def serving_odds_fact(results: Results) -> str | None:
    """Say how often the round count of a serving run catches a real difference, or ``None``.

    A serving run is one whose sides are all serving sides. The sentence is
    ``pairbench.report.odds.odds_line`` for the run's paired rounds, its
    number of primary cases and of subjects, and its rule, counted over every
    primary comparison of the document whatever a report shows. A run with no
    primary comparison has none.
    """
    from pairbench.plan import SERVING_MORE_ROUNDS  # the plan module imports this package

    if not results.sides or any(side.kind != KIND_SERVE for side in results.sides):
        return None
    primary = [c for c in results.comparisons if c.primary]
    if not primary:
        return None
    return sentence(
        odds_line(
            [c.n_rounds for c in primary],
            len({c.case for c in primary}),
            subjects=len({c.subject for c in primary}),
            rule=_rule_as_graded(results.rule),
            more_rounds=SERVING_MORE_ROUNDS,
        )
    )


def _rule_as_graded(rule: RuleInfo) -> str:
    """The rule's name, or, for a rule named ``strict`` whose recorded fields differ from
    those of the default rule, a name that says so: the simulation graded the default."""
    default = STRICT.to_json()
    if rule.name == STRICT.name and any(
        key in default and default[key] != value for key, value in rule.fields.items()
    ):
        return f"{rule.name} with other settings"
    return rule.name


def control_fact(results: Results) -> str:
    """Return the state of the positive control in one sentence."""
    control = results.controls.positive
    if control.status == "not_run":
        return "Positive control: not run."
    entry = control.entry or NONE_SHOWN
    if control.status == "ok":
        return f"Positive control {entry}: ok."
    failed = [
        row.case if row.ratio is not None else f"{row.case} (no ratio could be read)"
        for row in control.cases
        if not row.passed
    ]
    return (
        f"Positive control {entry}: failed on {', '.join(failed)}; "
        "every comparison of this run is NO VERDICT."
    )


def floor_facts(comparisons: Sequence[Comparison]) -> list[str]:
    """Return the footer facts on noise floors that were supplied, provisional or one-sided."""
    facts: list[str] = []
    if any(c.floor.source == "supplied" for c in comparisons):
        facts.append("Noise floors were supplied by the caller, not measured from twins.")
    provisional = [
        f"{side} on {c.case}"
        for c in comparisons
        for side, floor in ((c.subject, c.floor.subject), (c.baseline, c.floor.baseline))
        if floor is not None and floor.provisional
    ]
    if provisional:
        facts.append(
            "Provisional noise floor, from too few rounds: "
            + ", ".join(dict.fromkeys(provisional))
            + "."
        )
    one_sided = [c.case for c in comparisons if c.floor.mode == "ONE-SIDED"]
    if one_sided:
        facts.append("One-sided noise floor: " + ", ".join(dict.fromkeys(one_sided)) + ".")
    return facts


def sensitivity_facts(results: Results, comparisons: Sequence[Comparison]) -> list[str]:
    """Return what the comparisons read without the disturbed rounds, where rounds were set aside.

    Where the repeat was not computed, the fact says why.
    """
    cases = cases_of(results)
    facts: list[str] = []
    for c in comparisons:
        s = c.sensitivity
        where = f"{c.case} ({c.subject} against {c.baseline})"
        if s.not_computed is not None:
            facts.append(
                f"Without disturbed rounds, {where}: not computed, "
                f"{NOT_COMPUTED_WORDS.get(s.not_computed, s.not_computed)}."
            )
        elif s.rounds_set_aside:
            ratio = NONE_SHOWN if s.ratio is None else ratio_text(s.ratio)
            word = (
                NONE_SHOWN
                if s.outcome is None
                else verdict_word(s.outcome, _kind(cases.get(c.case)))
            )
            agrees = "agrees" if s.agrees else "differs"
            facts.append(
                f"Without disturbed rounds {rounds_list(s.rounds_set_aside)}, {where}: "
                f"{ratio} {word}, {agrees}."
            )
    return facts


def rounds_list(rounds: Sequence[int]) -> str:
    """Return a list of round numbers as text: ``3, 4``."""
    return ", ".join(str(r) for r in rounds)


def driver_fact(results: Results) -> str | None:
    """Return which driver read the values and the versions of the tool it wraps, when known.

    Sides read by different drivers, or by different versions of one tool,
    are named one by one (``pairbench.model.driver_text``).
    """
    return driver_text(results)


def energy_fact(results: Results) -> str | None:
    """Return what the energy cases cover, when power was sampled."""
    if results.energy is None:
        return None
    return f"{ENERGY_LABEL}: it leaves out {', '.join(results.energy.excludes)}."


def raw_p_fact(results: Results) -> str:
    """The footer sentence of a rule that grades every case on its uncorrected p-value.

    It says why the p-value shown can be smaller than the corrected one that
    the results keep.
    """
    return raw_p_note(results.rule, results.comparisons)


def degraded_checks(results: Results) -> tuple[Degraded, ...]:
    """Return the checks that did not pass, each entry once, in the order first seen.

    A run checks the machine once before the locks and once at the short
    recheck after them, and pooled results hold the checks of each capture,
    so ``machine_state.degraded`` can hold one entry more than once. Entries
    of one check that differ in status or reason are each kept; so are two
    plug-in checks, which share the name ``plugin``.
    """
    return tuple(dict.fromkeys(results.machine_state.degraded))


def footer(results: Results, comparisons: Sequence[Comparison]) -> list[str]:
    """Return the facts of the footer that is always printed, one sentence each.

    The test and the number of paired rounds; for a serving run, how often
    its round count catches a real difference; the family size in plain
    words; the rule; the machine state; the baseline; the state of the
    positive control; every check that did not pass, each entry once
    (``degraded_checks``); a floor that was supplied,
    provisional or one-sided; what the comparisons read without disturbed
    rounds; the launch-cost note when it applies; the driver and the tool
    versions; what the energy cases cover.
    """
    facts = [rounds_fact(comparisons)]
    odds = serving_odds_fact(results)
    if odds is not None:
        facts.append(odds)
    if graded_on_raw_p(results):
        facts.append(raw_p_fact(results))
    else:
        facts.append(f"{STAR} {results.rule.plain}.")
        if any(not c.primary for c in comparisons):
            facts.append(SECONDARY_P_FACT)
    facts.append(f"Rule: {results.rule.name}.")
    facts.append(f"Machine state: {results.machine_state.status}.")
    baselines = baseline_names(results)
    if len(baselines) > 1:
        facts.append(f"Baselines: {', '.join(baselines)}.")
    else:
        facts.append(f"Baseline: {baseline_name(results) or 'none'}.")
    facts.append(control_fact(results))
    for check in degraded_checks(results):
        facts.append(f"Check {check.name}: {check.status} ({check.message}).")
    facts.extend(floor_facts(comparisons))
    facts.extend(outputs_facts(comparisons))
    facts.extend(sensitivity_facts(results, comparisons))
    for note in results.notes:
        if note.code == NOTE_LAUNCH_COST_SHARE:
            facts.append(note.message)
    for fact in (driver_fact(results), energy_fact(results)):
        if fact is not None:
            facts.append(fact)
    facts.extend(team_facts(results))
    facts.extend(warning_facts(results))
    return facts


# The notes on the load beside a run that every report repeats in its footer.
WARNING_NOTES: Final[tuple[str, ...]] = (
    NOTE_MOST_ROUNDS_DISTURBED,
    NOTE_TEAM_PINNED_UNDER_LOAD,
    NOTE_TEAM_FULL_WIDTH,
    NOTE_BESIDE_SIGN_FLIPPED,
)
# The words of each label of the load beside a run.
LOAD_WORDS: Final[Mapping[str, str]] = {
    "quiet": "quiet",
    "loaded": "LOADED",
    "unknown": "not known",
}
# The words of each change of direction under generated load.
CHANGE_WORDS: Final[Mapping[str, str]] = {
    "flipped": "FLIPPED",
    "lost": "direction lost",
    "appeared": "direction appeared",
}


def cores_text(value: float) -> str:
    """Write a count of busy cores with one decimal: ``0.1``, ``2.0``, ``15.8``."""
    return f"{value:.1f}"


def load_fact(load: MachineLoad | None) -> str | None:
    """Return the load beside a run in one sentence, or ``None`` when it was not recorded.

    ``Load: quiet, other work kept a median of 0.1 and at most 0.4 of 16 CPUs busy over 12
    rounds; no round above 2.0.``
    """
    if load is None:
        return None
    label = LOAD_WORDS[load.label]
    if load.median is None or load.max is None:
        return f"Load: {label}, no round gave a count of busy CPUs ({load.cpus} CPUs)."
    text = (
        f"Load: {label}, other work kept a median of {cores_text(load.median)} and at most "
        f"{cores_text(load.max)} of {load.cpus} CPUs busy over {load.rounds} "
        f"{'round' if load.rounds == 1 else 'rounds'}"
    )
    if load.upper_bound:
        text += (
            ", counting a side's own load in where it reports no CPU time of its own, so at "
            "most that (pin a CPU set with --cpus to leave it out)"
        )
    elif load.estimated:
        text += ", an image side's own load left out as its container's processor time estimates it"
    if load.generated is not None:
        text += f", beside the generated load's median of {cores_text(load.generated)} more"
    flag = cores_text(load.flag_cores)
    if load.rounds_over:
        text += f"; {load.rounds_over} of {load.rounds} rounds above {flag} (disturbed)"
    elif load.rounds_unjudged < load.rounds:
        text += f"; no round above {flag}"
    if load.rounds_unjudged:
        text += (
            f"; {load.rounds_unjudged} of {load.rounds} rounds could not be judged against "
            f"{flag}, as the witness counted a side's own load in"
        )
    return text + "."


def twin_fact(results: Results, subject: str, baseline: str) -> str | None:
    """Return the noise floor the twins measured for a pair, on its primary cases, or ``None``.

    Each side's floor is its largest over the pair's primary cases, with the spread of its
    ratios to its twin there, their interquartile range over their median; the strict
    rule's bar is the two floors added together. ``None`` when neither side has a floor:
    the noise column and the reasons of the table say why.
    """
    mine = [
        c
        for c in results.comparisons
        if c.primary and (c.subject, c.baseline) == (subject, baseline)
    ]
    if not mine:
        return None
    shown: list[str] = []
    for side, pick in ((subject, "subject"), (baseline, "baseline")):
        floors = [
            (getattr(c.floor, pick), c.floor.unit)
            for c in mine
            if getattr(c.floor, pick) is not None
        ]
        if not floors:
            continue
        floor, unit = max(floors, key=lambda pair: pair[0].value)
        text = f"{side} {floor_or(floor.value, unit, NONE_SHOWN)}"
        if floor.spread is not None:
            text += f" (spread {floor_or(floor.spread, 'fraction', NONE_SHOWN)})"
        shown.append(text)
    if not shown:
        return None
    return (
        f"Noise floor from the twins: {', '.join(shown)}, the largest over the primary cases; "
        "a gap counts as a difference only when it is wider than the bar, the floors of both "
        "sides added together."
    )


def table_facts(results: Results, subject: str, baseline: str) -> list[str]:
    """Return the facts printed under the title of a verdict table: the load beside the run
    and the noise floor its twins measured."""
    facts = [load_fact(results.machine_state.load), twin_fact(results, subject, baseline)]
    return [fact for fact in facts if fact is not None]


def team_fact(team: TeamSummary) -> str:
    """Return a side's thread team in one sentence.

    ``Team of new: 17 threads, 16 busy at once, allowed on 16 CPUs; at least 0.31 s waiting
    for a CPU per launch; OMP_NUM_THREADS=<hidden>; 24 launches seen.``
    """
    parts: list[str] = []
    if not team.launches:
        parts.append("not seen in any launch")
    else:
        seen = [f"{team.threads} {'thread' if team.threads == 1 else 'threads'}"]
        if team.busy_threads is not None:
            seen.append(f"{team.busy_threads} busy at once")
        if team.cpus is not None:
            seen.append(f"allowed on {team.cpus} CPUs")
        if team.one_per_cpu:
            seen.append(f"{team.pinned_threads} pinned one to each CPU")
        elif team.pinned_threads:
            seen.append(f"{team.pinned_threads} pinned to a single CPU")
        parts.append(", ".join(seen))
    parts.append(f"launch set {team.cpus_set}" if team.cpus_set else "not pinned")
    if team.launches and team.run_queue_wait_s is not None:
        parts.append(f"at least {team.run_queue_wait_s:.3g} s waiting for a CPU per launch")
    env = _env_words(team)
    if env:
        parts.append(env)
    if team.launches:
        parts.append(f"{team.launches} {'launch' if team.launches == 1 else 'launches'} seen")
    return f"Team of {team.name}: {'; '.join(parts)}."


# Where the variables of a thread team were read, when not from its process.
TEAM_SOURCE_WORDS: Final[Mapping[str, str]] = {
    "image": ", from the image and the launch settings",
    "settings": ", from the launch settings",
}


def _env_words(team: TeamSummary) -> str | None:
    if not team.variables:
        return "no thread variable set" if team.variables_source == "process" else None
    shown = " ".join(f"{name}={value}" for name, value in team.variables.items())
    return shown + TEAM_SOURCE_WORDS.get(team.variables_source, "")


def team_facts(results: Results) -> list[str]:
    """Return one sentence per side whose thread team the run watched."""
    return [team_fact(team) for team in results.teams or ()]


def warning_facts(results: Results) -> list[str]:
    """Return the notes on the load beside the run, each as a warning."""
    return [
        f"Warning, {note.code}: {note.message}."
        for note in results.notes
        if note.code in WARNING_NOTES
    ]


@dataclass(frozen=True)
class BesideTable:
    """The comparisons of a run with generated load: one row per primary case and pair,
    one column per level."""

    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    facts: tuple[str, ...]


def beside_cell(cell: BesideCell, case: Case | None) -> str:
    """Return one comparison at one level: ``1.26x faster FASTER``, with its change of
    direction against the level without generated load when it has one."""
    if cell.outcome is None:
        return NONE_SHOWN
    change = NONE_SHOWN
    if cell.ratio is not None:
        better = case.better if case is not None else "lower"
        change = change_text(cell.ratio, _kind(case), better=better)
    text = f"{change} {verdict_word(cell.outcome, _kind(case))}"
    moved = CHANGE_WORDS.get(cell.change or "")
    return f"{text} ({moved})" if moved else text


def beside_table(results: Results) -> BesideTable | None:
    """Return the table of a run with generated load, or ``None`` for a run without it."""
    summary = results.beside
    if summary is None:
        return None
    levels = summary.levels
    header = ("case", "pair", *(level.level for level in levels))
    cases = cases_of(results)
    rows = tuple(
        (
            case_label(row.case),
            f"{row.subject} vs {row.baseline}",
            *(beside_cell(cell, cases.get(row.case)) for cell in row.cells),
        )
        for row in summary.rows
    )
    facts = [
        "Each level ran in every round, in an order that turns from round to round, and was "
        "analyzed on its own, with its own twins, floors and correction; the verdicts above "
        f"are those of {BESIDE_IDLE}, and only they set the exit code."
    ]
    for level in levels:
        if level.level == BESIDE_IDLE:
            what = f"{BESIDE_IDLE}: no generated load"
        else:
            kind, _, percent = level.level.partition(":")
            each = (
                f"each sweeping a buffer of {summary.buffer_mib} MiB"
                if kind == "cache"
                else "each always running"
            )
            many = "process" if level.processes == 1 else "processes"
            what = f"{level.level}: {level.processes} {many}, {each} ({percent}% of the CPUs)"
        load = load_fact(level.load)
        rounds = f"{level.rounds} {'round' if level.rounds == 1 else 'rounds'}"
        facts.append(f"{what}, {rounds}. {load or 'Load: not recorded.'}")
    if summary.flipped:
        turns = "comparison turns" if summary.flipped == 1 else "comparisons turn"
        facts.append(
            f"{summary.flipped} {turns} the other way under generated load (FLIPPED): the "
            "result without load does not hold beside such load."
        )
    return BesideTable(header=header, rows=rows, facts=tuple(facts))


def resource_comparisons(results: Results) -> tuple[Comparison, ...]:
    """Return the comparisons of the resource cases, those under ``res/``."""
    return tuple(c for c in results.comparisons if c.case.startswith(RES_PREFIX))


def shareable_findings(diagnostics: Diagnostics) -> tuple[Finding, ...]:
    """Return the findings a report may show: made from resource figures and counters alone."""
    return diagnostics.shareable_findings()


def diagnostics_file(results: Results | None) -> str:
    """Return where the full diagnostics are, as a name in the run folder."""
    if results is not None and results.artifacts.diagnostics:
        return results.artifacts.diagnostics
    return FILE_DIAGNOSTICS


__all__ = [
    "CHANGE_WORDS",
    "ENERGY_LABEL",
    "ENERGY_METRICS",
    "IDENTITY_LABELS",
    "LOAD_WORDS",
    "NONE_SHOWN",
    "NOT_COMPUTED_WORDS",
    "REASON_WORDS",
    "SECONDARY_P_FACT",
    "STAR",
    "VIA_WORDS",
    "WARM_START_LABEL",
    "WARNING_NOTES",
    "BesideTable",
    "Row",
    "Table",
    "baseline_name",
    "baseline_names",
    "beside_cell",
    "beside_table",
    "case_label",
    "cases_of",
    "change_cell",
    "comparison_reason_words",
    "control_fact",
    "cores_text",
    "degraded_checks",
    "diagnostics_file",
    "driver_fact",
    "energy_fact",
    "floor_facts",
    "footer",
    "graded_on_raw_p",
    "load_fact",
    "noise_cell",
    "outputs_cell",
    "outputs_facts",
    "p_cell",
    "raw_p_fact",
    "reason_words",
    "resource_comparisons",
    "rounds_fact",
    "rounds_list",
    "row_of",
    "sensitivity_facts",
    "serving_odds_fact",
    "shareable_findings",
    "shown_comparisons",
    "table_facts",
    "tables",
    "team_fact",
    "team_facts",
    "twin_fact",
    "verdict_cell",
    "warning_facts",
]
