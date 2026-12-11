"""Launch the installed scoped bridge and prime its process-local verdict cache."""

import os
import runpy
import threading
from pathlib import Path


def main():
    policy = os.environ.get("YOLOBOX_PJ_GRANTS_FILE")
    if not policy:
        raise SystemExit("grant policy required")
    bridge = runpy.run_path(str(Path(__file__).with_name("bridge.py")))
    bridge["_ensure_pj"]()
    from pj.granted_history import warm_grants

    def warm():
        try:
            failed = warm_grants(policy, bridge["_require_classifier"], bridge["_redact"])
            print(f"Scoped history warm-up finished ({failed} failed)", flush=True)
        except Exception as exc:
            print(f"Scoped history warm-up failed ({type(exc).__name__})", flush=True)

    host = os.environ.get("PJ_AGENT_HISTORY_HOST", "127.0.0.1")
    port = int(os.environ.get("PJ_AGENT_HISTORY_PORT", "9346"))
    with bridge["make_server"](host, port) as server:
        threading.Thread(target=warm, daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
