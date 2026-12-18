# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The workflow that publishes server.json to the official MCP Registry.

The workflow is read as text, as the checks workflow is, because the tests import
only the standard library, pytest and pairbench at their top.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

WORKFLOW = ".github/workflows/publish-mcp-registry.yml"
# The registry's identity-token login grants the names io.github.<repository owner>/*.
GRANTED_PREFIX = "io.github."
TAG_CHECK = 'if ! [[ "$TAG" =~ ^v[0-9]+\\.[0-9]+\\.[0-9]+$ ]]; then'
TAG_PRINT = 'echo "tag $TAG"'
CHECKOUT_REF = "ref: refs/tags/${{ env.TAG }}"
SKIP_PRERELEASE = (
    "if: ${{ github.event_name == 'workflow_dispatch' || !github.event.release.prerelease }}"
)
VERSION_GUARD = (
    "'.version == $v and (.packages | length > 0) and all(.packages[]; .version == $v)' \\"
)
LOGIN = "run: '\"$RUNNER_TEMP/mcp-publisher\" login github-oidc'"
PUBLISH = "run: '\"$RUNNER_TEMP/mcp-publisher\" publish --skip-existing server.json'"
PYPI_WAIT = "      - name: PyPI serves the version of the package"
LISTED = "https://registry.modelcontextprotocol.io/v0.1/servers/${name//\\//%2F}/versions/$version"
PINNED_VERSION = re.compile(r"^      MCP_PUBLISHER_VERSION: v\d+\.\d+\.\d+$")
PINNED_SUM = re.compile(r"^      MCP_PUBLISHER_SHA256: [0-9a-f]{64}$")
MANUAL_RUN = "gh workflow run publish-mcp-registry.yml -f tag=vVERSION"


def _lines(repo_root: Path) -> list[str]:
    return (repo_root / WORKFLOW).read_text(encoding="utf-8").splitlines()


def _stripped(repo_root: Path) -> list[str]:
    return [line.strip() for line in _lines(repo_root)]


def test_it_runs_when_a_release_is_published_and_by_hand_with_a_tag(repo_root: Path) -> None:
    lines = _lines(repo_root)
    on = lines[lines.index("on:") + 1 : lines.index("permissions: {}")]

    assert [line for line in on if line.startswith("  ") and not line.startswith("   ")] == [
        "  release:",
        "  workflow_dispatch:",
    ]
    assert "    types: [published]" in on
    assert "        required: true" in on


def test_it_skips_a_prerelease_as_the_upload_to_pypi_does(repo_root: Path) -> None:
    assert SKIP_PRERELEASE in _stripped(repo_root)


def test_the_tag_is_checked_before_it_is_printed_or_checked_out(repo_root: Path) -> None:
    lines = _stripped(repo_root)

    assert lines.index(TAG_CHECK) < lines.index(TAG_PRINT) < lines.index(CHECKOUT_REF)


def test_server_json_must_name_the_version_of_the_tag(repo_root: Path) -> None:
    assert VERSION_GUARD in _stripped(repo_root)


def test_it_logs_in_after_the_wait_for_pypi_and_publishes_after_the_login(
    repo_root: Path,
) -> None:
    lines = _lines(repo_root)
    stripped = _stripped(repo_root)

    assert lines.index(PYPI_WAIT) < stripped.index(LOGIN) < stripped.index(PUBLISH)
    assert stripped.index(PUBLISH) < stripped.index(f'url="{LISTED}"')


def test_mcp_publisher_is_pinned_to_one_release_and_its_sum(repo_root: Path) -> None:
    lines = _lines(repo_root)

    assert len([line for line in lines if PINNED_VERSION.match(line)]) == 1
    assert len([line for line in lines if PINNED_SUM.match(line)]) == 1
    assert 'echo "$MCP_PUBLISHER_SHA256  $archive" | sha256sum --check --strict' in _stripped(
        repo_root
    )


def test_the_entry_is_in_the_names_the_identity_token_grants(repo_root: Path) -> None:
    server = json.loads((repo_root / "server.json").read_text(encoding="utf-8"))
    owner = server["repository"]["url"].removeprefix("https://github.com/").split("/")[0]

    assert server["repository"]["source"] == "github"
    assert server["name"].split("/")[0] == GRANTED_PREFIX + owner


def test_the_contributing_guide_names_the_workflow_and_how_to_run_it_by_hand(
    repo_root: Path,
) -> None:
    text = (repo_root / "CONTRIBUTING.md").read_text(encoding="utf-8")

    assert f"`{WORKFLOW}`" in text
    assert MANUAL_RUN in text
    assert "mcp-publisher login github --token" not in text
