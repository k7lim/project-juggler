#!/usr/bin/env bash
# Install, preview or remove the macOS LaunchAgent that pulls Janine and Lex
# history into ~/.local/share/pj/mirrors/ on a schedule (pj-kbv).
#
# Display name: "Project Juggler - Pull Janine and Lex History"
# Label:        local.project-juggler.mirror-sync
#
# The job runs scripts/sync-mirrors.sh --no-refresh; the separate
# "Project Juggler - Refresh History Index" job (com.yolobox.pj-index-refresh,
# every 5 minutes) indexes whatever this job pulls.
#
# Usage:
#   scripts/install-mirror-sync-launchagent.sh --print      # show launcher + plist, change nothing
#   scripts/install-mirror-sync-launchagent.sh              # install (or reinstall) and load
#   scripts/install-mirror-sync-launchagent.sh --uninstall  # unload and remove launcher + plist
#
# Environment overrides:
#   PJ_MIRROR_NODES     default "janine=pj-janine lex"
#   PJ_MIRROR_INTERVAL  seconds between runs, default 3600
set -euo pipefail

LABEL="local.project-juggler.mirror-sync"
DISPLAY_NAME="Project Juggler - Pull Janine and Lex History"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SYNC_SCRIPT="$REPO_ROOT/scripts/sync-mirrors.sh"
NODES="${PJ_MIRROR_NODES:-janine=pj-janine lex}"
INTERVAL="${PJ_MIRROR_INTERVAL:-3600}"
LAUNCHER_DIR="$HOME/Library/Application Support/Descriptive Login Items/bin"
LAUNCHER="$LAUNCHER_DIR/$DISPLAY_NAME"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/pj-mirror-sync.log"
DOMAIN="gui/$(id -u)"

MODE=install
case "${1:-}" in
  "") ;;
  --print) MODE=print ;;
  --uninstall) MODE=uninstall ;;
  -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
  *) echo "Unknown argument: $1" >&2; exit 2 ;;
esac

[ "$(uname -s)" = Darwin ] || { echo "macOS only." >&2; exit 1; }

launcher_text() {
  cat <<EOF
#!/bin/sh
# $DISPLAY_NAME
# Installed by $REPO_ROOT/scripts/install-mirror-sync-launchagent.sh
exec /bin/bash "\$@"
EOF
}

plist_text() {
  # shellcheck disable=SC2086
  /usr/bin/python3 - "$LABEL" "$LAUNCHER" "$SYNC_SCRIPT" "$INTERVAL" "$LOG" "$REPO_ROOT" $NODES <<'PY'
import plistlib, sys
label, launcher, script, interval, log, repo, *nodes = sys.argv[1:]
plist = {
    "Label": label,
    "Program": launcher,
    "ProgramArguments": ["/bin/bash", script, "--no-refresh", *nodes],
    "WorkingDirectory": repo,
    "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    "StartInterval": int(interval),
    "RunAtLoad": True,
    "ProcessType": "Background",
    "LowPriorityIO": True,
    "StandardOutPath": log,
    "StandardErrorPath": log,
}
sys.stdout.buffer.write(plistlib.dumps(plist))
PY
}

is_loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

case "$MODE" in
  print)
    echo "== $LAUNCHER"; launcher_text
    echo "== $PLIST"; plist_text
    ;;

  uninstall)
    if is_loaded; then launchctl bootout "$DOMAIN/$LABEL"; echo "Unloaded $LABEL"; fi
    rm -f "$PLIST" "$LAUNCHER"
    echo "Removed $PLIST and launcher. Mirrors and $LOG are kept."
    ;;

  install)
    [ -x "$SYNC_SCRIPT" ] || { echo "Missing $SYNC_SCRIPT" >&2; exit 1; }
    for p in "$LAUNCHER" "$PLIST"; do
      [ -L "$p" ] && { echo "Refusing: $p is a symlink" >&2; exit 1; }
    done
    if [ -e "$LAUNCHER" ] && ! grep -q "^# $DISPLAY_NAME\$" "$LAUNCHER"; then
      echo "Refusing: $LAUNCHER exists and was not written by this installer" >&2; exit 1
    fi

    mkdir -p "$LAUNCHER_DIR" "$(dirname "$PLIST")" "$(dirname "$LOG")"
    tmp_l="$(mktemp "$LAUNCHER_DIR/.launcher.XXXXXX")"
    launcher_text > "$tmp_l"; chmod 755 "$tmp_l"; /bin/sh -n "$tmp_l"
    mv "$tmp_l" "$LAUNCHER"

    tmp_p="$(mktemp "${TMPDIR:-/tmp}/$LABEL.XXXXXX")"
    plist_text > "$tmp_p"
    plutil -lint "$tmp_p" >/dev/null
    chmod 644 "$tmp_p"

    if is_loaded; then launchctl bootout "$DOMAIN/$LABEL"; fi
    mv "$tmp_p" "$PLIST"
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "Installed and loaded $LABEL ($DISPLAY_NAME): every ${INTERVAL}s, nodes: $NODES"
    echo "Log: $LOG"
    ;;
esac
