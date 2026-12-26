"""Calls to public MCP servers. They answer a tool call without a handshake, so each call is one POST.

    mcp.call("https://mcp.kiwi.com", "search-flight", {...}, "itineraries")

To explore a server:  python -m flights_cli.net.mcp URL [TOOL '{json args}']
"""

import json
import re
import sys
import uuid

from .proxy import Route
from .web import LIMITED_S, WebError, failure, fetch_by, read_json, through

HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
_routes = {}  # server URL -> Route


def _rpc(px, url, method, params):
    """The result of one JSON-RPC request through exit `px`. The reply is JSON, or an event stream that holds it."""
    payload = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": params}
    body = fetch_by(px, url, body=payload, headers=HEADERS, timeout=90)[1]
    events = re.sub(r"\r\n?", "\n", body).split("\n\n")
    data = ["\n".join(line[5:] for line in event.split("\n") if line.startswith("data:")) for event in events]
    for text in [d for d in data if d.strip()] or [body]:
        reply = read_json(text)  # the answer, or a notification
        if reply.get("error"):
            raise _tool_error(method, str(reply["error"]))
        if "result" in reply:
            return reply["result"]
    raise failure(f"{method}: the answer has no result")


def _tool_error(tool, text):
    """The error for a tool's own message. Only a message about a passing problem gets a wait."""
    told = re.search(r"try again in (\d+) second", text, re.IGNORECASE)
    limited = re.search(r"too many requests|rate limit", text, re.IGNORECASE)
    passing = re.search(r"busy|something went wrong|try again later|internal (server )?error", text, re.IGNORECASE)
    wait = max(1, int(told[1])) if told else LIMITED_S if limited else 5 if passing else None
    return WebError(f"{tool}: {text[:600]}", wait=wait)


def _tool(px, url, tool, args):
    """structuredContent when present, else the text content, parsed as JSON when possible."""
    res = _rpc(px, url, "tools/call", {"name": tool, "arguments": args})
    text = "\n".join(c.get("text", "") for c in res.get("content", []))
    if res.get("isError"):
        raise _tool_error(tool, text)
    if res.get("structuredContent") is not None:
        return res["structuredContent"]
    try:
        return json.loads(text)
    except ValueError:
        return text


def call(url, tool, args, key):
    """The value of `key` in the answer of one tool call. Raises WebError, also when the answer
    is an error or has no `key`."""

    def ask(px):
        answer = _tool(px, url, tool, args)
        if not isinstance(answer, dict):
            answer = {"error": answer}
        if answer.get("error") or key not in answer:
            raise _tool_error(tool, str(answer.get("error") or f"no {key} in the answer"))
        return answer[key]

    return through(_routes.setdefault(url, Route()), ask)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        for t in through(Route(), lambda px: _rpc(px, sys.argv[1], "tools/list", {}))["tools"]:
            print(t["name"], "-", (t.get("description") or "")[:120].replace("\n", " "))
    else:
        tool_args = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        out = through(Route(), lambda px: _tool(px, *sys.argv[1:3], tool_args))
        print(json.dumps(out, indent=1) if not isinstance(out, str) else out)
