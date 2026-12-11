"""Slice 4 (pj-261): PJ_REMOTE_URL / PJ_REMOTE_TOKEN client tests."""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from pj import cli


def _start_mock_server(expected_token: str):
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):  # noqa: N802
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {expected_token}":
                body = json.dumps({"ok": False, "kind": "auth", "error": "unauthorized"}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append({"path": self.path, "payload": payload})

            if self.path == "/search":
                resp = {
                    "ok": True,
                    "results": [{
                        "id": "p1",
                        "name": "demo",
                        "path": "/w/demo",
                        "match_fields": ["content"],
                        "matching_sessions": [{
                            "session_id": "remote-s1",
                            "agent": "claude_code",
                            "snippet": "remote match snippet",
                            "match_type": "content",
                            "msg_idx": 7,
                        }],
                    }],
                }
                if payload.get("compact"):
                    resp["compact"] = 'search: "beacon" (1 result(s))\n- remote-s1 [claude_code] #7: remote match snippet'
            elif self.path == "/chat":
                resp = {
                    "ok": True,
                    "total_messages": 20,
                    "session": {
                        "session_id": payload["session_id"],
                        "agent": "claude_code",
                        "title": "Remote Session",
                        "messages": [
                            {"idx": 7, "role": "assistant", "content": "remote answer"},
                        ],
                    },
                }
                if payload.get("compact"):
                    resp["compact"] = "# Remote Session\n[#7 assistant]\nremote answer"
            else:
                self.send_response(404)
                self.end_headers()
                return

            body = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", received


def test_remote_search_and_chat_compact_and_json(monkeypatch, tmp_path, capsys):
    token_file = tmp_path / "remote.token"
    token_file.write_text("tok-test-999\n")

    server, url, received = _start_mock_server("tok-test-999")
    monkeypatch.setenv("PJ_REMOTE_URL", url)
    monkeypatch.setenv("PJ_REMOTE_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("PJ_REMOTE_TOKEN", raising=False)

    try:
        # Compact remote search
        cli.main(["search", "beacon", "--compact", "--max-chars", "500"])
        out = capsys.readouterr().out
        assert "remote-s1" in out
        assert "#7" in out
        assert received[-1]["path"] == "/search"
        assert received[-1]["payload"]["compact"] is True
        assert received[-1]["payload"]["max_chars"] == 500

        # JSON remote search
        cli.main(["search", "beacon", "--limit", "5"])
        env = json.loads(capsys.readouterr().out)
        assert env["success"] is True
        assert env["meta"]["source"] == "remote"
        assert env["data"][0]["matching_sessions"][0]["msg_idx"] == 7

        # Compact remote chat with --around and --window
        cli.main(["chat", "remote-s1", "--around", "7", "--window", "2", "--compact", "--max-chars", "400"])
        chat_out = capsys.readouterr().out
        assert "[#7 assistant]" in chat_out
        assert received[-1]["path"] == "/chat"
        assert received[-1]["payload"]["around"] == 7
        assert received[-1]["payload"]["window"] == 2
        assert received[-1]["payload"]["compact"] is True
        assert received[-1]["payload"]["max_chars"] == 400

        # Wrong token surfaces clean error envelope
        monkeypatch.setenv("PJ_REMOTE_TOKEN", "wrong-token")
        with pytest.raises(SystemExit) as exc:
            cli.main(["search", "beacon"])
        assert exc.value.code == 1
        err_env = json.loads(capsys.readouterr().out)
        assert err_env["success"] is False
        assert "401" in err_env["meta"]["error"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("command", ["search", "chat"])
def test_socket_timeout_uses_cli_error_envelope(command, monkeypatch, capsys):
    def timeout(*args, **kwargs):
        raise socket.timeout("socket timed out")

    monkeypatch.setenv("PJ_REMOTE_URL", "http://localhost:9999")
    monkeypatch.setattr("urllib.request.urlopen", timeout)
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "demo"])
    assert exc.value.code == 1
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["success"] is False
    assert f"/{command} timed out after 30s" in envelope["meta"]["error"]
