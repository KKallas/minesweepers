#!/usr/bin/env python3
"""Install the Minesweeper module into the Imp framework.

Generates the workflow files inside Imp/workflows/minesweeper_server/ and
activates the workflow in .imp/config.json.  Run this once after cloning
so everything is wired up — no need to commit anything to the Imp repo.

Usage:
    python install_imp.py            # install
    python install_imp.py --remove   # uninstall
"""

import argparse
import json
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent
IMP_DIR = ROOT / "Imp"
WORKFLOW_DIR = IMP_DIR / "workflows" / "minesweeper_server"
CONFIG_FILE = ROOT / ".imp" / "config.json"
WORKFLOW_NAME = "minesweeper_server"

# ---------------------------------------------------------------------------
# Workflow file contents — the single source of truth lives right here.
# ---------------------------------------------------------------------------

README_MD = textwrap.dedent("""\
    # Minesweeper Server

    Start and stop the shared-state Minesweeper server from the project root.

    1. Click **Start** to launch the server — it pauses the workflow so you can play
    2. Open the game URL shown in the queue popup
    3. Click **Stop server** in the queue popup to shut it down and finish the workflow
""")

STEP_1 = textwrap.dedent('''\
    """Start the Minesweeper server and make the game available via public/."""

    import subprocess
    import sys
    from pathlib import Path

    PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
    IMP_ROOT = PROJECT_ROOT / "Imp"
    SERVER_SCRIPT = PROJECT_ROOT / "minesweeper_server.py"
    PUBLIC_FILE = IMP_ROOT / "public" / "minesweeper.html"

    DEFAULT_PORT = 8765
    DASHBOARD_PORT = 8421


    def run(context):
        if not SERVER_SCRIPT.exists():
            return {"ok": False, "output": f"Not found: {SERVER_SCRIPT}"}

        # Start the server process (--no-iframe: we manage the public file ourselves)
        result = subprocess.run(
            [sys.executable, str(SERVER_SCRIPT), "--port", str(DEFAULT_PORT), "--no-iframe"],
            capture_output=True, text=True, cwd=str(PROJECT_ROOT), timeout=15,
        )
        if result.returncode != 0:
            return {"ok": False, "output": result.stderr or result.stdout}

        # Make the game available through the Imp server
        PUBLIC_FILE.parent.mkdir(parents=True, exist_ok=True)
        PUBLIC_FILE.write_text(
            \'<!DOCTYPE html>\\n<html><head><meta charset="utf-8"><title>Minesweeper</title>\\n\'
            \'<style>html,body{margin:0;padding:0;height:100%;background:#0d1117;}</style>\\n\'
            \'</head><body>\\n\'
            f\'<iframe src="http://localhost:{DEFAULT_PORT}" \'
            \'style="display:block;width:100%;height:100vh;border:0;" \'
            \'allow="clipboard-write"></iframe>\\n\'
            \'</body></html>\\n\'
        )

        game_url = f"http://localhost:{DASHBOARD_PORT}/public/minesweeper.html"

        return {
            "pause": True,
            "title": "Minesweeper server running",
            "detail_html": (
                "<h3>Minesweeper Server Running</h3>"
                f\'<p><a href="{game_url}" target="_blank"\'
                \' style="display:inline-block;padding:8px 20px;background:#58a6ff;color:#fff;\'
                \' border-radius:6px;text-decoration:none;font-weight:600;font-size:14px;">\'
                "Open Game</a></p>"
            ),
            "actions": [{"label": "Stop server", "action": "continue"}],
            "ok": True,
            "output": f"Game available at {game_url}",
        }
''')

STEP_2 = textwrap.dedent('''\
    """Stop the Minesweeper server and remove the public game file."""

    import subprocess
    import sys
    from pathlib import Path

    PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
    IMP_ROOT = PROJECT_ROOT / "Imp"
    STOP_SCRIPT = PROJECT_ROOT / "minesweeper_stop.py"
    PUBLIC_FILE = IMP_ROOT / "public" / "minesweeper.html"


    def run(context):
        # Remove the public access file
        PUBLIC_FILE.unlink(missing_ok=True)

        # Stop the server process
        if not STOP_SCRIPT.exists():
            return {"ok": True, "output": "Game removed. Stop script not found."}

        result = subprocess.run(
            [sys.executable, str(STOP_SCRIPT)],
            capture_output=True, text=True, cwd=str(PROJECT_ROOT), timeout=10,
        )

        output = (result.stdout or "").strip()
        if result.returncode != 0:
            return {"ok": False, "output": f"Stop failed: {(result.stderr or \'\').strip() or output}"}

        return {"ok": True, "output": output or "Server stopped, game removed."}
''')

# ---------------------------------------------------------------------------
# Install / Remove logic
# ---------------------------------------------------------------------------


def install():
    if not IMP_DIR.is_dir():
        print(f"ERROR: Imp directory not found at {IMP_DIR}", file=sys.stderr)
        print("Make sure the Imp submodule is initialised (git submodule update --init).")
        return 1

    # Create workflow directory
    WORKFLOW_DIR.mkdir(parents=True, exist_ok=True)

    # Write workflow files
    (WORKFLOW_DIR / "README.md").write_text(README_MD)
    (WORKFLOW_DIR / "step_1_start_server.py").write_text(STEP_1)
    (WORKFLOW_DIR / "step_2_stop_server.py").write_text(STEP_2)
    print(f"  Wrote workflow files to {WORKFLOW_DIR.relative_to(ROOT)}/")

    # Activate in .imp/config.json
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    if CONFIG_FILE.exists():
        config = json.loads(CONFIG_FILE.read_text())
    else:
        config = {"setup_complete": True, "active_workflows": [], "active_tools": ["render", "imp", "github"]}

    workflows = config.setdefault("active_workflows", [])
    if WORKFLOW_NAME not in workflows:
        workflows.append(WORKFLOW_NAME)
        CONFIG_FILE.write_text(json.dumps(config, indent=2) + "\n")
        print(f"  Activated workflow '{WORKFLOW_NAME}' in .imp/config.json")
    else:
        print(f"  Workflow '{WORKFLOW_NAME}' already active in .imp/config.json")

    print("\nDone! The minesweeper workflow is installed.")
    print("Run it from Imp with: python tools/imp/run_workflow.py minesweeper_server --wait")
    return 0


def remove():
    removed = False

    # Remove workflow files
    if WORKFLOW_DIR.is_dir():
        for f in WORKFLOW_DIR.iterdir():
            if f.name != "__pycache__":
                f.unlink()
        # Clean up __pycache__ if present
        pycache = WORKFLOW_DIR / "__pycache__"
        if pycache.is_dir():
            for f in pycache.iterdir():
                f.unlink()
            pycache.rmdir()
        WORKFLOW_DIR.rmdir()
        print(f"  Removed {WORKFLOW_DIR.relative_to(ROOT)}/")
        removed = True

    # Deactivate in config
    if CONFIG_FILE.exists():
        config = json.loads(CONFIG_FILE.read_text())
        workflows = config.get("active_workflows", [])
        if WORKFLOW_NAME in workflows:
            workflows.remove(WORKFLOW_NAME)
            CONFIG_FILE.write_text(json.dumps(config, indent=2) + "\n")
            print(f"  Deactivated workflow '{WORKFLOW_NAME}' in .imp/config.json")
            removed = True

    if not removed:
        print("Nothing to remove — workflow was not installed.")
    else:
        print("\nDone! Minesweeper workflow removed from Imp.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Install Minesweeper module into Imp")
    parser.add_argument("--remove", action="store_true", help="Uninstall the workflow from Imp")
    args = parser.parse_args()

    if args.remove:
        return remove()
    return install()


if __name__ == "__main__":
    sys.exit(main())
