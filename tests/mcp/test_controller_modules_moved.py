"""The controller-MCP client and orchestrator moved under app/mcp/; old paths still work."""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("old_path", "new_path", "name"),
    [
        ("app.tools.mcp_literature_client", "app.mcp.controller_client", "MCPLiteratureClient"),
        ("app.tools.mcp_literature_client", "app.mcp.controller_client", "MCPConnectionError"),
        ("app.watcher.orchestrator_mcp", "app.mcp.controller_orchestrator", "OrchestratorService"),
        ("app.watcher.orchestrator_mcp", "app.mcp.controller_orchestrator", "SearchPapersRequest"),
    ],
)
def test_old_path_reexports_the_moved_object(old_path, new_path, name):
    old = importlib.import_module(old_path)
    new = importlib.import_module(new_path)

    assert getattr(old, name) is getattr(new, name)
    assert getattr(new, name).__module__ == new_path


@pytest.mark.parametrize(
    "script",
    ["app/mcp/controller_orchestrator.py", "app/watcher/orchestrator_mcp.py"],
)
def test_orchestrator_loads_as_a_script_without_shadowing_packages(script):
    # Mimics `python <script>`: the script's directory leads sys.path. app/mcp/http.py must not
    # shadow the stdlib `http`, and nothing in app/ may shadow the `mcp` SDK.
    path = BACKEND_ROOT / script
    code = (
        "import runpy, sys\n"
        f"sys.path[0] = {str(path.parent)!r}\n"
        f"ns = runpy.run_path({str(path)!r}, run_name='script_check')\n"
        "import http.client, mcp.client.streamable_http\n"
        "assert ns['app'].title == 'POLARIS MCP Orchestrator'\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND_ROOT.parent, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr
