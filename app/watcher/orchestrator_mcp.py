"""Old path, kept so existing imports and script runs work. The code is in
`app/mcp/controller_orchestrator.py`.
"""

import sys
from pathlib import Path

if __package__ in {None, ""}:
    # The backend root, not app/: with app/ on the path, app/mcp would shadow the `mcp` package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.mcp.controller_orchestrator import *  # noqa: E402,F401,F403

if __name__ == "__main__":
    import runpy

    # By path: run_module would warn, since the import above already loaded the module.
    target = Path(__file__).resolve().parents[1] / "mcp" / "controller_orchestrator.py"
    runpy.run_path(str(target), run_name="__main__")
