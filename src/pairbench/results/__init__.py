# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The results document: its JSON Schemas, its writer and its figures.

The JSON Schemas of the capture, the results document, the config and the
diagnostics document ship with the package under ``schema/``.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any, Final

SCHEMA_NAMES: Final[tuple[str, ...]] = ("capture", "results", "config", "diagnostics")
# The version of each document's schema, as its file name under ``schema/`` gives it.
_SCHEMA_VERSIONS: Final[dict[str, int]] = {
    "capture": 2,
    "results": 2,
    "config": 1,
    "diagnostics": 1,
}


def schema_text(name: str) -> str:
    """Return a shipped JSON Schema as text.

    ``name`` is ``capture``, ``results``, ``config`` or ``diagnostics``.
    """
    if name not in SCHEMA_NAMES:
        raise ValueError(f"no schema named {name!r}; there are {', '.join(SCHEMA_NAMES)}")
    file = resources.files(__name__).joinpath(
        "schema", f"{name}.v{_SCHEMA_VERSIONS[name]}.schema.json"
    )
    return file.read_text(encoding="utf-8")


def load_schema(name: str) -> dict[str, Any]:
    """Return a shipped JSON Schema as a dict."""
    loaded: dict[str, Any] = json.loads(schema_text(name))
    return loaded
