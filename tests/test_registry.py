"""Official MCP Registry metadata (issue #227)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

REGISTRY_NAME = "io.github.hybridindie/comfyui-mcp-secure"
SCHEMA = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
ROOT = Path(__file__).resolve().parents[1]


def _server() -> dict:
    return json.loads((ROOT / "server.json").read_text(encoding="utf-8"))


def _project() -> dict:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]


def test_server_json_matches_the_package():
    server = _server()
    project = _project()

    assert server["$schema"] == SCHEMA
    assert server["name"] == REGISTRY_NAME
    assert server["version"] == project["version"]
    assert 1 <= len(server["description"]) <= 100

    repository = server["repository"]
    assert repository["source"] == "github"
    assert repository["url"] == "https://github.com/hybridindie/comfyui_mcp"

    assert server["websiteUrl"].startswith("https://")

    packages = server["packages"]
    assert len(packages) == 1
    package = packages[0]
    assert package["registryType"] == "pypi"
    assert package["identifier"] == project["name"]
    assert package["version"] == project["version"]
    assert package["runtimeHint"] == "uvx"
    assert package["transport"] == {"type": "stdio"}


def test_environment_variables_are_well_formed():
    package = _server()["packages"][0]
    variables = package["environmentVariables"]
    names = [variable["name"] for variable in variables]

    assert len(names) == len(set(names))
    for variable in variables:
        assert variable["name"].isupper()
        assert variable["format"] in {"string", "number", "boolean", "filepath"}
        assert variable["isRequired"] is False
        if "choices" in variable:
            assert variable["default"] in variable["choices"]


def test_readme_carries_the_ownership_token():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    token = rf"mcp-name:\s*{re.escape(REGISTRY_NAME)}(?=\s|-->|$)"

    assert re.search(token, readme), (
        "README.md must contain `mcp-name: "
        f"{REGISTRY_NAME}` on its own line; the registry checks it against the "
        "PyPI description."
    )
