# Audience grants for the host history bridge

The Yolobox bridge serves the agent-facing `POST /search` and `POST /chat` routes. Its grant-aware handler requires the matching version of `pj.granted_history` in the checkout configured by `YOLOBOX_PJ_CHECKOUT`. The owner CLI and local census dashboard have broader access. Keep those surfaces and raw transcripts outside the restricted agent's reach.

## Configure the listener

Set `YOLOBOX_PJ_GRANTS_FILE` in the host bridge environment to an absolute path readable by the service and writable only by the owner. Install the updated bridge and restart it to select the scoped handler. This selects grant enforcement for every listener in that process, including loopback and trusted remote mode. A configured remote bind may still require its existing startup token. Requests use the bearer tokens listed in the grants file. An absent environment setting preserves the legacy listener. An explicitly configured missing, empty or malformed file fails closed.

Give each audience a distinct randomly generated bearer token. Use the existing client settings `PJ_REMOTE_URL` and `PJ_REMOTE_TOKEN_FILE`. Keep the policy outside agent-writable trees. Each key under `tokens` is the lowercase hexadecimal SHA-256 of the UTF-8 bearer token, excluding the token file's trailing newline. An empty record list grants access to no history.

```json
{
  "tokens": {
    "<sha256-of-audience-token>": [
      {
        "session_id": "<exact-parser-session-id>",
        "source_path": "/absolute/host/path/to/a/session.jsonl",
        "agent": "codex",
        "project": "public-project-label",
        "messages": ["<sha256-of-one-normalized-message-content>"],
        "title_sha256": "<sha256-of-approved-normalized-title>"
      }
    ]
  }
}
```

The host loads the exact source using the named parser and verifies the parsed session ID and agent. Use the original store source path for database-backed sessions, including its session selector. The project string is an owner-approved display label and filter. It can differ from the private filesystem path. The session ID, agent, visible message roles and session start time are visible metadata for a released record.

A message hash grants every exact occurrence of that content in the specified session. Hash the UTF-8 normalized text including embedded or trailing newlines. An edited passage needs a new grant. Omit `title_sha256` to hide the title of a partially granted session. For a whole-session grant use `"messages": "all"`; this explicitly includes the title and future turns. The channel exclusions and classifier still apply. The signed URL check withholds fields containing the AWS-style `X-Amz-Signature` query parameter.

## What a client sees

The bridge reads the policy on each request, so replacing it atomically changes grants for subsequent requests. Only authorized, classifier-cleared text and approved project labels contribute to matches, snippets, rank, counts and pages. Search accepts a nonnegative `offset`; `total` counts matching visible projects before the limit. Direct reads accept an exact ID or a unique visible prefix. A missing or inaccessible session yields the same HTTP 404 and body. Message indexes and `around` operate on the visible transcript. Scoped routes bypass the shared search-result cache. The classifier can reuse content verdicts. Authenticated health reports availability without a history inventory.

Verify rollout with two clients that have different grants. A title-only query for a session restricted to one audience should return zero results for the other. Reading its ID should return 404. After removing a grant, repeat the same query and read with the same client.
