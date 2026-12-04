#!/usr/bin/env bash
# Pull read-only session mirrors from remote SSH/Tailscale nodes into
# ~/.local/share/pj/mirrors/<node>/<agent>/... and refresh the pj index.
#
# Hermes state.db is exported remotely with `source != 'cron'` (never raw-rsync
# a live WAL database) and streamed gzipped into an atomic local replacement.
#
# Usage:
#   scripts/sync-mirrors.sh [--no-refresh] <node[=ssh_host]> [...]
#   PJ_MIRROR_NODES="laptop=pj-laptop workstation" scripts/sync-mirrors.sh
set -euo pipefail

PJ_DATA_DIR="${PJ_DATA_DIR:-$HOME/.local/share/pj}"
MIRRORS_ROOT="$PJ_DATA_DIR/mirrors"
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=10"
DO_REFRESH=1

NODES=()
for arg in "$@"; do
  case "$arg" in
    --no-refresh) DO_REFRESH=0 ;;
    -h|--help)
      echo "Usage: $0 [--no-refresh] <node[=ssh_host]> [...]"
      echo "Or set PJ_MIRROR_NODES='node1=ssh_alias1 node2'"
      exit 0
      ;;
    *) NODES+=("$arg") ;;
  esac
done

if [ "${#NODES[@]}" -eq 0 ] && [ -n "${PJ_MIRROR_NODES:-}" ]; then
  # shellcheck disable=SC2206
  NODES=($PJ_MIRROR_NODES)
fi

if [ "${#NODES[@]}" -eq 0 ]; then
  echo "No mirror nodes specified. Pass <node[=ssh_host]> args or set PJ_MIRROR_NODES." >&2
  exit 2
fi

sync_hermes() {
  local node="$1"
  local host="$2"
  local dst_dir="$MIRRORS_ROOT/$node/hermes"
  local tmp_gz="$dst_dir/state.db.tmp.gz"
  local tmp_db="$dst_dir/state.db.tmp"
  mkdir -p "$dst_dir"
  chmod 700 "$dst_dir"

  echo "[$node] exporting non-cron Hermes sessions via $host..."
  if ssh $SSH_OPTS "$host" 'python3 -' > "$tmp_gz" <<'PYEOF'
import gzip, os, shutil, sqlite3, sys, tempfile
from urllib.request import pathname2url

src_path = os.path.expanduser("~/.hermes/state.db")
if not os.path.isfile(src_path):
    sys.exit(3)

fd, tmp_path = tempfile.mkstemp(prefix="pj-hermes-export-", suffix=".db")
os.close(fd)
os.chmod(tmp_path, 0o600)

try:
    src = sqlite3.connect(f"file:{pathname2url(src_path)}?mode=ro", uri=True, timeout=5.0)
    dst = sqlite3.connect(tmp_path)
    dst.execute("PRAGMA journal_mode=DELETE")
    dst.execute("PRAGMA synchronous=OFF")

    for table in ("sessions", "messages"):
        row = src.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not row or not row[0]:
            sys.exit(4)
        dst.execute(row[0])

    s_cols = [r[1] for r in src.execute("PRAGMA table_info(sessions)")]
    m_cols = [r[1] for r in src.execute("PRAGMA table_info(messages)")]
    s_marks = ",".join("?" * len(s_cols))
    m_marks = ",".join("?" * len(m_cols))

    where_s = "COALESCE(source, '') != 'cron'" if "source" in s_cols else "1=1"
    s_rows = src.execute(f"SELECT {', '.join(s_cols)} FROM sessions WHERE {where_s}").fetchall()
    dst.executemany(f"INSERT INTO sessions ({', '.join(s_cols)}) VALUES ({s_marks})", s_rows)

    keep_ids = {r[0] for r in s_rows}
    if keep_ids:
        cur = src.execute(
            f"SELECT {', '.join(m_cols)} FROM messages WHERE COALESCE(role, '') != 'session_meta'"
        )
        sid_idx = m_cols.index("session_id")
        batch = []
        for row in cur:
            if row[sid_idx] in keep_ids:
                batch.append(row)
                if len(batch) >= 2000:
                    dst.executemany(f"INSERT INTO messages ({', '.join(m_cols)}) VALUES ({m_marks})", batch)
                    batch.clear()
        if batch:
            dst.executemany(f"INSERT INTO messages ({', '.join(m_cols)}) VALUES ({m_marks})", batch)

    dst.execute("CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id, id)")
    dst.commit()
    dst.close()
    src.close()

    with open(tmp_path, "rb") as fh, gzip.GzipFile(fileobj=sys.stdout.buffer, mode="wb", compresslevel=6) as gz:
        shutil.copyfileobj(fh, gz, length=1024 * 1024)
finally:
    try:
        os.unlink(tmp_path)
    except OSError:
        pass
PYEOF
  then
    gzip -dc "$tmp_gz" > "$tmp_db"
    rm -f "$tmp_gz" "$dst_dir/state.db-wal" "$dst_dir/state.db-shm"
    chmod 600 "$tmp_db"
    mv "$tmp_db" "$dst_dir/state.db"
    local size_h
    size_h=$(du -sh "$dst_dir/state.db" | awk '{print $1}')
    echo "[$node] hermes mirror updated ($size_h)"
    return 0
  else
    local rc=$?
    rm -f "$tmp_gz" "$tmp_db"
    if [ "$rc" -eq 3 ]; then
      echo "[$node] no ~/.hermes/state.db on $host (skipped)"
      return 0
    fi
    echo "[$node] WARNING: hermes export failed (rc=$rc)" >&2
    return 1
  fi
}

sync_rsync_dir() {
  local node="$1"
  local host="$2"
  local remote_rel="$3"
  local local_rel="$4"
  local dst="$MIRRORS_ROOT/$node/$local_rel"

  # Check if remote dir exists before rsyncing so missing agents stay clean.
  if ! ssh $SSH_OPTS "$host" "[ -d \"\$HOME/$remote_rel\" ]" 2>/dev/null; then
    return 0
  fi
  mkdir -p "$dst"
  echo "[$node] rsync ~/$remote_rel -> $dst"
  rsync -az --timeout=30 -e "ssh $SSH_OPTS" "$host:$remote_rel/" "$dst/"
}

sync_node() {
  local spec="$1"
  local node="${spec%%=*}"
  local host="${spec#*=}"
  if [ "$host" = "$spec" ]; then
    host="$node"
  fi
  mkdir -p "$MIRRORS_ROOT/$node"
  chmod 700 "$MIRRORS_ROOT/$node"

  if ! ssh $SSH_OPTS "$host" "true" 2>/dev/null; then
    echo "[$node] WARNING: $host unreachable over SSH; skipping" >&2
    return 1
  fi

  local ok=0
  sync_hermes "$node" "$host" && ok=1 || true
  sync_rsync_dir "$node" "$host" ".claude/projects" "claude/projects" && ok=1 || true
  sync_rsync_dir "$node" "$host" ".codex/sessions" "codex/sessions" && ok=1 || true
  sync_rsync_dir "$node" "$host" ".pi/agent/sessions" "pi/agent/sessions" && ok=1 || true

  if [ "$ok" -eq 1 ]; then
    touch "$MIRRORS_ROOT/$node/.last_sync"
    echo "[$node] sync complete ($(date -u +%Y-%m-%dT%H:%M:%SZ))"
  fi
}

for node in "${NODES[@]}"; do
  sync_node "$node" || true
done

if [ "$DO_REFRESH" -eq 1 ]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
  echo "[pj] refreshing session index..."
  PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}" python3 -m pj index refresh --pretty
fi
