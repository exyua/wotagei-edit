#!/usr/bin/env python3
"""Offline protocol selftest for mcp/wota_mcp.py (stdio JSON-RPC, no network)."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--adobe", action="store_true", help="also call wota_premiere status via existing AdobeBridge")
    args = ap.parse_args()
    proc = subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(HERE / "wota_mcp.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", bufsize=1)

    def call(qid, method, params=None):
        msg = {"jsonrpc": "2.0", "id": qid, "method": method}
        if params is not None:
            msg["params"] = params
        proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    init = call(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "selftest", "version": "1"}})
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    proc.stdin.flush()
    tools = call(2, "tools/list")
    ping = call(3, "ping")
    names = [t["name"] for t in tools["result"]["tools"]]
    print(json.dumps({"server": init["result"]["serverInfo"], "tools": names, "ping": ping.get("result")}, ensure_ascii=False))
    if args.adobe:
        adobe = call(4, "tools/call", {"name": "wota_premiere", "arguments": {"action": "status"}})
        print(json.dumps({"adobe_status_isError": adobe["result"].get("isError"), "text": adobe["result"]["content"][0]["text"][:400]}, ensure_ascii=False))
    proc.stdin.close()
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    assert len(names) >= 7, names
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
