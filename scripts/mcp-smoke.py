#!/usr/bin/env python3
"""Small stdio MCP smoke test used inside the GitHub-built image."""

import json
import os
import subprocess
import sys


def request(process, request_id, method, params=None):
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    process.stdin.write(json.dumps(message) + "\n")
    process.stdin.flush()
    while True:
        line = process.stdout.readline()
        if not line:
            raise RuntimeError(process.stderr.read())
        response = json.loads(line)
        if response.get("id") == request_id:
            if "error" in response:
                raise RuntimeError(response["error"])
            return response["result"]


environment = os.environ.copy()
environment["MEDIATRANSCRIPT_WORKER_SUPERVISED"] = "1"
process = subprocess.Popen(
    [sys.executable, "-m", "mediatranscript", "stdio"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    env=environment,
)
try:
    request(process, 1, "initialize", {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "ci-smoke", "version": "1"},
    })
    process.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    process.stdin.flush()
    tools = request(process, 2, "tools/list")
    names = {item["name"] for item in tools["tools"]}
    expected = {"guide", "start_transcription", "get_status", "get_metadata", "get_transcript", "get_summary", "list_jobs", "cancel_job", "delete_job"}
    missing = expected - names
    if missing:
        raise RuntimeError(f"missing MCP tools: {sorted(missing)}")
    result = request(process, 3, "tools/call", {"name": "list_jobs", "arguments": {"limit": 1}})
    if not result.get("content"):
        raise RuntimeError("list_jobs returned no content")
finally:
    process.terminate()
    process.wait(timeout=10)
