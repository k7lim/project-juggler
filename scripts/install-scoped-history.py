"""Install the separate per-caller history LaunchAgent from committed sources."""

import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = Path.home() / ".local/share/pj-scoped-history"
LABEL = "local.project-juggler.scoped-history"
LAUNCHER = "Project Juggler - Scoped History"
PORT = 9346


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge-repo", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    domain = f"gui/{os.getuid()}"
    plist = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    policy = SUPPORT / "grants.json"
    if not policy.is_file() or policy.is_symlink() or policy.stat().st_mode & 0o077:
        parser.error("provision a private grants.json in the support directory first")
    if plist.exists() or (SUPPORT / LAUNCHER).exists():
        parser.error("installation already exists")
    bridge = git(args.bridge_repo, "show", "HEAD:example/yolobox-pj-query-server.py")
    if b"class GrantedQueryHandler(" not in bridge:
        parser.error("bridge checkout lacks the grant-aware handler")
    with tempfile.TemporaryDirectory(dir=SUPPORT) as staging:
        stage = Path(staging)
        for name in (
            git(ROOT, "ls-tree", "-r", "--name-only", "HEAD", "pj")
            .decode()
            .splitlines()
        ):
            if name.endswith(".py"):
                path = stage / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(git(ROOT, "show", "HEAD:" + name))
        (stage / "bridge.py").write_bytes(bridge)
        (stage / "run.py").write_text(
            "import os, runpy\n"
            'bridge = runpy.run_path(os.path.join(os.path.dirname(__file__), "bridge.py"))\n'
            'if not os.environ.get("YOLOBOX_PJ_GRANTS_FILE"):\n'
            '    raise SystemExit("grant policy required")\n'
            f'with bridge["make_server"]("127.0.0.1", {PORT}) as server:\n'
            "    server.serve_forever()\n"
        )
        # Install the Python package and launcher outside the agent workspace.
        runtime = SUPPORT / "runtime"
        stage.rename(runtime)
    launcher = SUPPORT / LAUNCHER
    launcher.write_text('#!/bin/sh\nexec /usr/bin/python3 -I "$@"\n')
    launcher.chmod(0o700)
    with plist.open("xb") as out:
        plistlib.dump(
            {
                "Label": LABEL,
                "Program": str(launcher),
                "ProgramArguments": [str(launcher), str(runtime / "run.py")],
                "RunAtLoad": True,
                "KeepAlive": {"SuccessfulExit": False},
                "WorkingDirectory": str(SUPPORT),
                "EnvironmentVariables": {
                    "YOLOBOX_PJ_GRANTS_FILE": str(policy),
                    "YOLOBOX_PJ_CHECKOUT": str(runtime),
                    "PJ_BACKEND": "fs",
                    "YOLOBOX_PJ_CLASSIFIER_MODEL": "gemma-4-e2b-it",
                    "YOLOBOX_PJ_CLASSIFIER_REASONING": "none",
                },
                "StandardOutPath": str(SUPPORT / "service.log"),
                "StandardErrorPath": str(SUPPORT / "service.log"),
            },
            out,
        )
    subprocess.run(["plutil", "-lint", str(plist)], check=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)


if __name__ == "__main__":
    main()
