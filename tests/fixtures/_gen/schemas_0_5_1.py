# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Copy the capture and results schemas of pairbench 0.5.1 into the fixtures.

Version 0.5.1 is the last release that writes version 1 of the capture and of
the results document. Its two JSON Schemas are the check an earlier release
makes, so the tests hold that each refuses a document of version 2, and that
a document of version 1 still reads. The files are taken byte for byte from
the release's tag, so nothing in them was measured.

    python tests/fixtures/_gen/schemas_0_5_1.py

needs a git checkout that holds the tag ``v0.5.1``, and writes
``tests/fixtures/schemas/capture.v1.schema.json`` and
``tests/fixtures/schemas/results.v1.schema.json`` with their
``*.provenance.json`` sidecars.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / "schemas"
GENERATOR = "tests/fixtures/_gen/schemas_0_5_1.py"
TAG = "v0.5.1"
NAMES = ("capture.v1.schema.json", "results.v1.schema.json")


def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        source = Path("src", "pairbench", "results", "schema", name).as_posix()
        data = subprocess.run(
            ["git", "show", f"{TAG}:{source}"],
            cwd=HERE,
            check=True,
            capture_output=True,
        ).stdout
        (FIXTURES / name).write_bytes(data)
        sidecar = {
            "generator": GENERATOR,
            "seed": None,
            "tool": "pairbench",
            "version": "0.5.1",
            "synthetic": True,
            "source": f"{source} at the tag {TAG}",
        }
        (FIXTURES / f"{name}.provenance.json").write_text(
            json.dumps(sidecar, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
