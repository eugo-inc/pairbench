# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The output check of an analysis and several baselines in one results document.

Synthetic captures only: the values are made up, and so are the outputs each
round launch keeps.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Callable
from typing import Any

import pytest

from pairbench.errors import Refusal
from pairbench.model import (
    NOTE_OUTPUTS_DISAGREE,
    NOTE_OUTPUTS_NOT_CHECKED,
    NOTE_OUTPUTS_NOT_REPEATABLE,
    STRICT,
    Capture,
    Comparison,
    Results,
)
from pairbench.report import sensitivity_facts
from pairbench.results import load_schema
from pairbench.stats.analyze import NOTE_POOL_BASELINE, analyze_captures, pool_refusals
from pairbench.stats.holm import holm
from pairbench.stats.selftest import synthetic_capture

R16 = 16
ANSWER = "answer 42\n"


def shared(round_: int) -> float:
    return 1.0 + round_ / 64


def halved(entry: str, case: str, round_: int, u: float) -> float:
    """``new`` reads half of ``old``, ``mid`` three quarters; a twin is 1 percent off in turn."""
    scale = {"new": 0.5, "mid": 0.75}.get(entry.split("~")[0], 1.0)
    side = scale * shared(round_)
    if entry.endswith("~same"):
        return side * (1.01 if round_ % 2 else 0.99)
    return side


def doubled(entry: str, case: str, round_: int, u: float) -> float:
    """``new`` reads twice ``old``: it is slower."""
    side = (2.0 if entry.startswith("new") else 1.0) * shared(round_)
    if entry.endswith("~same"):
        return side * (1.01 if round_ % 2 else 0.99)
    return side


def with_outputs(
    cap: Capture, outputs: Callable[[str, int], str | None], **settings: Any
) -> Capture:
    """Turn the check on in the recorded config and give each round launch its outputs."""
    config = {**cap.header.config, "outputs": {"rule": "exact", **settings}}
    header = dataclasses.replace(cap.header, config=config)
    launches = []
    for launch in cap.launches:
        text = outputs(launch.name, launch.round) if launch.phase == "round" else None
        if text is not None:
            launch = dataclasses.replace(
                launch,
                outputs=text,
                outputs_sha256=hashlib.sha256(text.encode()).hexdigest(),
            )
        launches.append(launch)
    return dataclasses.replace(cap, header=header, launches=tuple(launches))


def same_answer(name: str, round_: int) -> str:
    return ANSWER


def analyze(cap: Capture, **options: Any) -> Results:
    return analyze_captures((cap,), rule=STRICT, **options)


def only(results: Results, subject: str = "new", baseline: str = "old") -> Comparison:
    (found,) = [c for c in results.comparisons if (c.subject, c.baseline) == (subject, baseline)]
    return found


def notes(results: Results, code: str) -> list[str]:
    return [n.message for n in results.notes if n.code == code]


def valid(results: Results) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(results.to_json(), load_schema("results"))


# ---------------------------------------------------------------------------
# The output check
# ---------------------------------------------------------------------------


def test_outputs_that_agree_keep_the_verdict_and_show_the_check() -> None:
    results = analyze(with_outputs(synthetic_capture(halved), same_answer))
    c = only(results)
    assert (c.verdict, c.outcome, c.reason) == ("FASTER", "better", None)
    assert c.outputs is not None
    assert (c.outputs.rule, c.outputs.status) == ("exact", "agree")
    assert (c.outputs.rounds_checked, c.outputs.rounds_agreed) == (R16, R16)
    assert c.outputs.first_round_differs is None
    assert c.outputs.check is not None and c.outputs.check.passed is True
    assert c.outputs.check.compared == len(ANSWER)
    assert results.notes == ()
    valid(results)


def test_a_faster_subject_whose_outputs_differ_is_unresolved() -> None:
    def outputs(name: str, round_: int) -> str:
        return "answer 41\n" if name.startswith("new") and round_ >= 3 else ANSWER

    results = analyze(with_outputs(synthetic_capture(halved), outputs))
    c = only(results)
    assert (c.verdict, c.outcome, c.reason, c.reasons) == (
        "UNRESOLVED",
        "unresolved",
        "outputs_disagree",
        ("outputs_disagree",),
    )
    assert c.ratio == pytest.approx(0.5)
    assert c.outputs is not None
    assert (c.outputs.status, c.outputs.rounds_checked, c.outputs.rounds_agreed) == (
        "disagree",
        R16,
        2,
    )
    assert c.outputs.first_round_differs == 3
    assert c.outputs.check is not None
    assert (c.outputs.check.reason, c.outputs.check.first_difference) == ("outputs_differ", 8)
    assert notes(results, NOTE_OUTPUTS_DISAGREE) == [
        "the outputs of new differ from those of old under the rule exact in 14 of 16 rounds "
        "checked, first in round 3 (the outputs differ): a FASTER or BETTER case of new against "
        "old is UNRESOLVED"
    ]
    valid(results)


def test_a_slower_subject_whose_outputs_differ_keeps_its_verdict() -> None:
    def outputs(name: str, round_: int) -> str:
        return "answer 41\n" if name.startswith("new") else ANSWER

    results = analyze(with_outputs(synthetic_capture(doubled), outputs))
    c = only(results)
    assert (c.verdict, c.outcome) == ("SLOWER", "worse")
    assert c.outputs is not None and c.outputs.status == "disagree"
    assert len(notes(results, NOTE_OUTPUTS_DISAGREE)) == 1


def test_a_side_that_differs_from_its_own_twin_leaves_the_pair_not_judged() -> None:
    def outputs(name: str, round_: int) -> str:
        return f"sampled {round_}\n" if name == "new~same" else ANSWER

    results = analyze(with_outputs(synthetic_capture(halved), outputs))
    c = only(results)
    assert (c.verdict, c.reason) == ("UNRESOLVED", "outputs_not_checked")
    assert c.outputs is not None
    assert (c.outputs.status, c.outputs.not_repeatable) == ("not_repeatable", ("new",))
    assert c.outputs.rounds_agreed == R16
    assert notes(results, NOTE_OUTPUTS_NOT_REPEATABLE) == [
        "the outputs of new differ from those of its own twin in round 1 under the rule exact: "
        "the side does not give the same outputs twice, so the check of new against old cannot "
        "judge the pair, and a FASTER or BETTER case of new against old is UNRESOLVED"
    ]
    assert notes(results, NOTE_OUTPUTS_DISAGREE) == []


def test_a_check_with_no_outputs_to_compare_is_not_checked() -> None:
    results = analyze(with_outputs(synthetic_capture(halved), lambda name, round_: None))
    c = only(results)
    assert (c.verdict, c.reason) == ("UNRESOLVED", "outputs_not_checked")
    assert c.outputs is not None
    assert (c.outputs.status, c.outputs.rounds_checked, c.outputs.check) == (
        "not_checked",
        0,
        None,
    )
    assert len(notes(results, NOTE_OUTPUTS_NOT_CHECKED)) == 1
    valid(results)


def test_with_the_check_off_a_comparison_has_no_outputs_and_writes_no_key() -> None:
    results = analyze(synthetic_capture(halved))
    c = only(results)
    assert c.outputs is None
    assert "outputs" not in results.to_json()["comparisons"][0]
    assert Results.from_json(results.to_json()) == results


def test_numbers_within_the_tolerance_agree_and_outside_it_do_not() -> None:
    def outputs(name: str, round_: int) -> str:
        return "1.0 2.0000001\n" if name.startswith("new") else "1.0 2.0\n"

    cap = synthetic_capture(halved)
    close = analyze(with_outputs(cap, outputs, rule="numeric", rel_tol=1e-6))
    far = analyze(with_outputs(cap, outputs, rule="numeric", rel_tol=1e-9))
    assert (only(close).verdict, only(far).verdict) == ("FASTER", "UNRESOLVED")
    check = only(far).outputs
    assert check is not None and check.check is not None
    assert (check.check.reason, check.check.first_difference) == ("outside_tolerance", 1)
    assert check.check.max_abs_error == pytest.approx(1e-7)


def test_tokens_agree_at_the_share_the_rule_asks_for() -> None:
    def outputs(name: str, round_: int) -> str:
        return "1 2 3 9\n" if name.startswith("new") else "1 2 3 4\n"

    cap = synthetic_capture(halved)
    most = analyze(with_outputs(cap, outputs, rule="tokens", min_share=0.75))
    every = analyze(with_outputs(cap, outputs, rule="tokens"))
    first_three = analyze(with_outputs(cap, outputs, rule="tokens", positions=3))
    assert [only(r).verdict for r in (most, every, first_three)] == [
        "FASTER",
        "UNRESOLVED",
        "FASTER",
    ]


def test_outputs_too_large_to_keep_are_compared_by_their_hash_under_exact_only() -> None:
    def large(cap: Capture, text_of: Callable[[str], str]) -> Capture:
        launches = tuple(
            dataclasses.replace(
                x,
                outputs=None,
                outputs_sha256=hashlib.sha256(text_of(x.name).encode()).hexdigest(),
            )
            if x.phase == "round"
            else x
            for x in cap.launches
        )
        return dataclasses.replace(cap, launches=launches)

    cap = with_outputs(synthetic_capture(halved), same_answer)
    same = analyze(large(cap, lambda name: ANSWER))
    other = analyze(large(cap, lambda name: "x" if name.startswith("new") else ANSWER))
    numeric = with_outputs(synthetic_capture(halved), same_answer, rule="numeric")
    unread = analyze(large(numeric, lambda name: ANSWER))
    assert only(same).verdict == "FASTER"
    first = only(same).outputs
    assert first is not None and first.check is not None and first.check.compared == 0
    assert only(other).reason == "outputs_disagree"
    assert only(unread).reason == "outputs_not_checked"


def test_outputs_that_do_not_read_as_numbers_disagree() -> None:
    def outputs(name: str, round_: int) -> str:
        return "1.0 two\n" if name.startswith("new") else "1.0 2.0\n"

    results = analyze(with_outputs(synthetic_capture(halved), outputs, rule="numeric"))
    check = only(results).outputs
    assert check is not None and check.check is not None
    assert (check.status, check.check.reason) == ("disagree", "outputs_unreadable")


def test_a_recorded_outputs_table_that_is_not_valid_leaves_the_check_off() -> None:
    cap = with_outputs(synthetic_capture(halved), same_answer, rule="made-up")
    assert only(analyze(cap)).outputs is None


# ---------------------------------------------------------------------------
# Several baselines
# ---------------------------------------------------------------------------


def test_each_subject_is_compared_with_each_baseline_and_corrected_together() -> None:
    cap = synthetic_capture(halved, subjects=("new", "mid"))
    one = analyze(cap)
    both = analyze(cap, baseline=("old", "mid"))
    assert [(c.subject, c.baseline) for c in both.comparisons] == [("new", "old"), ("new", "mid")]
    assert both.rule.family_size == 2
    assert both.rule.plain == "corrected for testing 2 cases at once"
    raw = [c.p_raw for c in both.comparisons]
    assert all(p is not None for p in raw)
    assert [c.p_corrected for c in both.comparisons] == pytest.approx(holm(raw))  # type: ignore[arg-type]
    assert [s.role for s in both.sides if s.name in ("new", "mid", "old")] == [
        "subject",
        "baseline",
        "baseline",
    ]
    assert only(one, "mid", "old").verdict == "FASTER"
    assert only(both, "new", "mid").verdict == "FASTER"
    valid(both)


def test_the_baselines_are_compared_in_the_order_they_are_named() -> None:
    cap = synthetic_capture(halved, subjects=("new", "mid"))
    results = analyze(cap, baseline=["mid", "old"])
    assert [c.baseline for c in results.comparisons] == ["mid", "old"]


def test_a_capture_that_records_two_baselines_compares_with_both() -> None:
    cap = synthetic_capture(halved, subjects=("new", "mid"))
    sides = tuple(
        dataclasses.replace(s, role="baseline") if s.name == "mid" else s for s in cap.sides
    )
    results = analyze(dataclasses.replace(cap, sides=sides))
    assert [(c.subject, c.baseline) for c in results.comparisons] == [
        ("new", "mid"),
        ("new", "old"),
    ]


def test_naming_every_side_a_baseline_is_refused() -> None:
    cap = synthetic_capture(halved)
    with pytest.raises(Refusal) as caught:
        analyze(cap, baseline=("new", "old"))
    assert (caught.value.code, caught.value.exit_code) == ("E_USAGE", 2)
    assert caught.value.message == (
        "every side is named a baseline (new, old): a subject is a side that is not one"
    )


def test_a_baseline_that_is_no_side_is_refused() -> None:
    cap = synthetic_capture(halved)
    with pytest.raises(Refusal) as caught:
        analyze(cap, baseline=("old", "made-up"))
    assert caught.value.message == "'made-up' is no subject or baseline of the capture"


def test_an_empty_list_of_baselines_is_refused() -> None:
    with pytest.raises(Refusal) as caught:
        analyze(synthetic_capture(halved), baseline=())
    assert caught.value.code == "E_USAGE"


def test_the_output_check_covers_each_pair_of_several_baselines() -> None:
    def outputs(name: str, round_: int) -> str:
        return "other\n" if name.startswith("mid") else ANSWER

    cap = with_outputs(synthetic_capture(halved, subjects=("new", "mid")), outputs)
    results = analyze(cap, baseline=("old", "mid"))
    against_old, against_mid = (only(results, "new", b) for b in ("old", "mid"))
    assert against_old.outputs is not None and against_old.outputs.status == "agree"
    assert against_mid.outputs is not None and against_mid.outputs.status == "disagree"
    assert (against_old.verdict, against_mid.verdict) == ("FASTER", "UNRESOLVED")


def test_the_same_bytes_agree_also_where_they_do_not_read_as_numbers() -> None:
    def outputs(name: str, round_: int) -> str:
        return "1.0 nan\n"

    results = analyze(with_outputs(synthetic_capture(halved), outputs, rule="numeric"))
    check = only(results).outputs
    assert check is not None and check.check is not None
    assert (check.status, check.check.passed, check.check.agreed) == ("agree", True, 2)


# ---------------------------------------------------------------------------
# Pools, empty outputs and the comparison without disturbed rounds
# ---------------------------------------------------------------------------


def noisy(entry: str, case: str, round_: int, u: float) -> float:
    """``halved`` with a little of the capture's own noise, so two captures hold different rows."""
    return halved(entry, case, round_, u) * (1 + 0.001 * u)


def _differing(name: str, round_: int) -> str:
    return "answer 41\n" if name.startswith("new") else ANSWER


def _close_numbers(name: str, round_: int) -> str:
    return "1.0\n" if name.startswith("new") else "1.0000001\n"


@pytest.mark.parametrize(
    ("first", "second", "words"),
    [
        (
            lambda: synthetic_capture(noisy, capture_id="a", seed=1),
            lambda: with_outputs(synthetic_capture(noisy, capture_id="b", seed=2), _differing),
            "off against exact (source stdout)",
        ),
        (
            lambda: with_outputs(synthetic_capture(noisy, capture_id="a", seed=1), _differing),
            lambda: synthetic_capture(noisy, capture_id="b", seed=2),
            "exact (source stdout) against off",
        ),
        (
            lambda: with_outputs(
                synthetic_capture(noisy, capture_id="a", seed=1),
                _close_numbers,
                rule="numeric",
                rel_tol=1e-3,
            ),
            lambda: with_outputs(synthetic_capture(noisy, capture_id="b", seed=2), _close_numbers),
            "numeric (rel_tol 0.001, abs_tol 0, source stdout) against exact (source stdout)",
        ),
        (
            lambda: with_outputs(
                synthetic_capture(noisy, capture_id="a", seed=1), same_answer, source="marked"
            ),
            lambda: with_outputs(synthetic_capture(noisy, capture_id="b", seed=2), same_answer),
            "exact (source marked) against exact (source stdout)",
        ),
    ],
)
def test_captures_whose_output_checks_differ_are_not_pooled(
    first: Callable[[], Capture], second: Callable[[], Capture], words: str
) -> None:
    a, b = first(), second()
    with pytest.raises(Refusal) as caught:
        analyze_captures((a, b), rule=STRICT)
    assert (caught.value.code, caught.value.exit_code) == ("E_POOL_OUTPUTS", 6)
    assert caught.value.message == (
        f"the output check differs between the captures a and b: {words}"
    )
    assert [r.code for r in pool_refusals([a, b])] == ["E_POOL_OUTPUTS"]


def test_captures_with_the_same_output_check_or_none_are_pooled() -> None:
    off = analyze_captures(
        (
            synthetic_capture(noisy, capture_id="a", seed=1),
            synthetic_capture(noisy, capture_id="b", seed=2),
        ),
        rule=STRICT,
    )
    assert only(off).outputs is None
    on = analyze_captures(
        (
            with_outputs(synthetic_capture(noisy, capture_id="a", seed=1), same_answer),
            with_outputs(synthetic_capture(noisy, capture_id="b", seed=2), same_answer),
        ),
        rule=STRICT,
    )
    c = only(on)
    assert c.outputs is not None
    assert (c.verdict, c.outputs.status, c.outputs.rounds_checked) == ("FASTER", "agree", 2 * R16)


@pytest.mark.parametrize(
    ("rule", "text"),
    [("exact", ""), ("numeric", ""), ("tokens", ""), ("numeric", " \n"), ("tokens", "\n\n")],
)
def test_outputs_that_hold_nothing_on_both_sides_are_not_checked(rule: str, text: str) -> None:
    results = analyze(with_outputs(synthetic_capture(halved), lambda name, round_: text, rule=rule))
    c = only(results)
    assert (c.verdict, c.outcome, c.reason) == ("UNRESOLVED", "unresolved", "outputs_not_checked")
    assert c.outputs is not None
    assert (c.outputs.status, c.outputs.rounds_checked, c.outputs.check) == (
        "not_checked",
        0,
        None,
    )
    assert notes(results, NOTE_OUTPUTS_NOT_CHECKED) == [
        f"no round holds outputs of both new and old that the rule {rule} can compare, so a "
        "FASTER or BETTER case of new against old is UNRESOLVED: outputs are kept from the "
        "standard output of command, Python environment and image sides, a round where both "
        "outputs are empty, or under numeric or tokens hold no word, compares nothing, and only "
        "the rule exact compares outputs larger than the capture keeps"
    ]
    valid(results)


def test_an_empty_output_against_one_that_holds_words_disagrees() -> None:
    def outputs(name: str, round_: int) -> str:
        return "" if name.startswith("new") else ANSWER

    c = only(analyze(with_outputs(synthetic_capture(halved), outputs)))
    assert c.outputs is not None
    assert (c.verdict, c.outputs.status) == ("UNRESOLVED", "disagree")


def test_without_disturbed_rounds_a_downgraded_comparison_reads_unresolved() -> None:
    cap = with_outputs(synthetic_capture(halved, disturbed=(3,), rounds=20), _differing)
    results = analyze(cap)
    c = only(results)
    assert (c.verdict, c.reason) == ("UNRESOLVED", "outputs_disagree")
    assert (c.sensitivity.rounds_set_aside, c.sensitivity.outcome, c.sensitivity.agrees) == (
        (3,),
        "unresolved",
        True,
    )
    assert sensitivity_facts(results, results.comparisons) == [
        "Without disturbed rounds 3, matmul (new against old): 0.50x UNRESOLVED, agrees."
    ]


def test_pooled_captures_that_differ_in_a_second_baseline_get_the_note() -> None:
    def roles(cap: Capture, baselines: tuple[str, ...]) -> Capture:
        sides = tuple(
            s.with_role("baseline" if s.name in baselines else "subject")
            if s.role in ("subject", "baseline")
            else s
            for s in cap.sides
        )
        return dataclasses.replace(cap, sides=sides)

    a = roles(synthetic_capture(noisy, subjects=("new", "mid"), capture_id="a"), ("mid", "old"))
    b = roles(synthetic_capture(noisy, subjects=("new", "mid"), capture_id="b", seed=2), ("old",))
    results = analyze_captures((a, b), rule=STRICT)
    assert [(c.subject, c.baseline) for c in results.comparisons] == [
        ("new", "mid"),
        ("new", "old"),
    ]
    assert [(n.code, n.message) for n in results.notes] == [
        (
            NOTE_POOL_BASELINE,
            "the pooled captures do not name one baseline (mid and old in a, old in b); mid and "
            "old, the baselines of the first capture, are the baselines of the pool; name the "
            "baselines to choose others",
        )
    ]
