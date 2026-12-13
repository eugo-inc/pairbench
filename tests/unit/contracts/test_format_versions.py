# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Version 2 of the capture and of the results: written always, version 1 still read.

Version 2 adds the output check and several baselines to version 1. A release
that reads only version 1 must refuse a version 2 document rather than read it
without what version 2 added, so the id changes; the schemas of 0.5.1, the last
release that writes version 1, are kept as fixtures and must refuse what this
release writes. A version 1 document is a version 2 document that uses none of
the additions, so it still reads, and is written back as version 2.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

import pairbench
from pairbench.errors import EXIT_OK, Refusal
from pairbench.model import SCHEMA_CAPTURE, SCHEMA_RESULTS, Capture, Results
from pairbench.results import load_schema

CAPTURE_V1 = "pairbench/capture/v1"
RESULTS_V1 = "pairbench/results/v1"
CAPTURE_V2 = "pairbench/capture/v2"
RESULTS_V2 = "pairbench/results/v2"

# The two schemas of 0.5.1, as its tag holds them (tests/fixtures/_gen/schemas_0_5_1.py).
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "schemas"
SHA256_0_5_1 = {
    "capture.v1.schema.json": "333ffd3827c9d01e17c7c274652662b9b225dc07b8cc383de075aa9baa0905d2",
    "results.v1.schema.json": "231fb6c402bab409f7d3d30ec14716d1a6df092592aceb05f60c542d85e80f5e",
}

QUICK = (
    "--gates",
    "off",
    "--rounds",
    "8",
    "--same-vs-same",
    "off",
    "--positive-control",
    "off",
    "--explain",
    "off",
    "--plots",
    "off",
)


def _schema_0_5_1(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return loaded


def _errors(schema: dict[str, Any], document: Any) -> list[str]:
    jsonschema = pytest.importorskip("jsonschema", reason="SKIPPED: needs the jsonschema module")
    validator = jsonschema.Draft202012Validator(schema)
    return sorted(error.message for error in validator.iter_errors(document))


def _run_with_two_baselines(cli: Any, folder: str) -> Any:
    """``pairbench run`` of one subject against two baselines, all three running ``true``."""
    return cli(
        "run",
        "--side",
        "new=cmd:true",
        "--side",
        "old=cmd:env true",
        "--side",
        "older=cmd:env -i true",
        "--baseline",
        "old,older",
        *QUICK,
        "--out",
        folder,
    )


def _as_version_1(capture: Path) -> None:
    """Rewrite a capture file's header to version 1, with the end hash a run would write."""
    lines = capture.read_bytes().splitlines(keepends=True)
    header = lines[0].replace(f'"{CAPTURE_V2}"'.encode(), f'"{CAPTURE_V1}"'.encode())
    assert header != lines[0]
    body = [header, *lines[1:-1]]
    end = json.loads(lines[-1])
    assert end["t"] == "end"
    end["sha256_of_preceding"] = hashlib.sha256(b"".join(body)).hexdigest()
    capture.write_bytes(b"".join([*body, (json.dumps(end, separators=(",", ":")) + "\n").encode()]))


@pytest.fixture
def in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_the_written_versions_are_2_and_the_shipped_schemas_name_them() -> None:
    assert (SCHEMA_CAPTURE, SCHEMA_RESULTS) == (CAPTURE_V2, RESULTS_V2)
    assert load_schema("results")["$id"] == RESULTS_V2
    assert load_schema("capture")["$id"] == CAPTURE_V2


@pytest.mark.parametrize(("name", "digest"), sorted(SHA256_0_5_1.items()))
def test_the_schemas_of_0_5_1_are_kept_byte_for_byte(name: str, digest: str) -> None:
    assert hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() == digest


def test_a_run_writes_version_2_and_the_schemas_of_0_5_1_refuse_it(cli: Any, in_tmp: Path) -> None:
    result = _run_with_two_baselines(cli, "run")

    assert result.code == EXIT_OK
    results = json.loads((in_tmp / "run" / "results.json").read_text(encoding="utf-8"))
    header = json.loads((in_tmp / "run" / "capture.jsonl").read_bytes().splitlines()[0])
    assert results["schema"] == RESULTS_V2
    assert header["schema"] == CAPTURE_V2
    assert sorted({(c["subject"], c["baseline"]) for c in results["comparisons"]}) == [
        ("new", "old"),
        ("new", "older"),
    ]
    assert _errors(load_schema("results"), results) == []
    assert f"'{RESULTS_V1}' was expected" in _errors(
        _schema_0_5_1("results.v1.schema.json"), results
    )
    assert f"'{CAPTURE_V1}' was expected" in _errors(
        _schema_0_5_1("capture.v1.schema.json"), header
    )


def test_a_version_1_results_document_reads_as_version_2(example_results: dict[str, Any]) -> None:
    example_results["schema"] = RESULTS_V1

    assert _errors(_schema_0_5_1("results.v1.schema.json"), example_results) == []
    results = Results.from_json(example_results)
    assert results.schema == RESULTS_V2
    assert results.to_json()["schema"] == RESULTS_V2
    assert (
        results.to_json() == Results.from_json({**example_results, "schema": RESULTS_V2}).to_json()
    )


def test_the_launch_cost_results_written_as_version_1_still_load(repo_root: Path) -> None:
    path = repo_root / "docs" / "figures" / "launch-cost" / "results.json"
    assert json.loads(path.read_text(encoding="utf-8"))["schema"] == RESULTS_V1

    results = pairbench.load_results(path)

    assert results.schema == RESULTS_V2
    assert json.loads(pairbench.render(results, "json"))["schema"] == RESULTS_V2


def test_a_version_1_capture_header_reads_as_version_2(
    example_capture_records: list[dict[str, Any]],
) -> None:
    example_capture_records[0]["schema"] = CAPTURE_V1

    capture = Capture.from_records(example_capture_records)

    assert capture.header.schema == CAPTURE_V2
    assert capture.to_records()[0]["schema"] == CAPTURE_V2


def test_a_version_1_capture_file_compares_complete_into_version_2_results(
    cli: Any, in_tmp: Path
) -> None:
    assert _run_with_two_baselines(cli, "run").code == EXIT_OK
    capture = in_tmp / "run" / "capture.jsonl"
    _as_version_1(capture)

    (read,) = pairbench.load_capture(capture)
    result = cli("compare", capture, "--out", "again")

    assert read.header.schema == CAPTURE_V2
    assert read.complete
    assert result.code == EXIT_OK, result.err
    again = json.loads((in_tmp / "again" / "results.json").read_text(encoding="utf-8"))
    assert again["schema"] == RESULTS_V2
    assert sorted({c["baseline"] for c in again["comparisons"]}) == ["old", "older"]


@pytest.mark.parametrize(
    ("record", "words"),
    [
        ("results", "Results.schema: expected one of 'pairbench/results/v2'"),
        ("capture", "Header.schema: expected one of 'pairbench/capture/v2'"),
    ],
)
def test_a_later_version_is_refused_not_read_as_this_one(
    example_results: dict[str, Any],
    example_capture_records: list[dict[str, Any]],
    record: str,
    words: str,
) -> None:
    with pytest.raises(Refusal, match=words) as caught:
        if record == "results":
            Results.from_json({**example_results, "schema": "pairbench/results/v3"})
        else:
            example_capture_records[0]["schema"] = "pairbench/capture/v3"
            Capture.from_records(example_capture_records)
    assert caught.value.code == "E_USAGE"
