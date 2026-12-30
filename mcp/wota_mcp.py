#!/usr/bin/env python3
"""Local-only stdio MCP bridge for wotagei-edit.

The fast path calls ``scripts/wota.py`` directly; this optional server exposes
the same deterministic stages to MCP clients and forwards Premiere/AE actions
to the already installed ``adobe_local`` bridge. No network listener is opened
and no media is uploaded.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parent
SKILL_DIR = MCP_DIR.parent
WOTA = SKILL_DIR / "scripts" / "wota.py"


def _run(argv: list[str], cwd: str, timeout: int = 900) -> tuple[int, str]:
    env = dict(os.environ)
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    text = (proc.stdout or "").rstrip()
    if proc.stderr:
        # Filter the recurring Chromium crashpad noise from tool shells when
        # possible; keep real diagnostics intact.
        err_lines = [ln for ln in proc.stderr.splitlines() if "crashpad" not in ln.lower()]
        if err_lines:
            text += ("\n" if text else "") + "\n".join(err_lines[-20:])
    return proc.returncode, text


def _wota(args: list[str], workdir: str | None, timeout: int = 900) -> tuple[int, str]:
    cwd = str(Path(workdir or os.environ.get("WOTA_WORKDIR") or os.getcwd()).resolve())
    return _run([sys.executable, "-B", "-X", "utf8", str(WOTA), *args], cwd, timeout)


def _ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _err(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def tool_inspect(a: dict) -> dict:
    args = ["prepare", a["video"], a["music"], a["lrc"], "--frames", str(int(a["frames"])),
            "--work", a.get("work", "work"), "--out", a.get("out", "result")]
    for key in ("ffmpeg", "font", "title", "artist"):
        if a.get(key):
            args += ["--" + key, str(a[key])]
    if a.get("carry"):
        args.append("--carry")
    code, out = _wota(args, a.get("workdir"))
    return _ok(out) if code == 0 else _err(out or f"wota prepare failed ({code})")


def tool_sync(a: dict) -> dict:
    args = ["sync", a["video"], a["music"], "--frames", str(int(a["frames"]))]
    if a.get("ffmpeg"):
        args += ["--ffmpeg", a["ffmpeg"]]
    if a.get("json_out"):
        args += ["--json-out", a["json_out"]]
    code, out = _wota(args, a.get("workdir"))
    return _ok(out) if code == 0 else _err(out or f"wota sync failed ({code})")


def tool_layers(a: dict) -> dict:
    args = ["layers", "--plan", a["plan"]]
    if a.get("out"):
        args += ["--out", a["out"]]
    code, out = _wota(args, a.get("workdir"))
    return _ok(out) if code == 0 else _err(out or f"wota layers failed ({code})")


def tool_render(a: dict) -> dict:
    args = ["render", "--plan", a["plan"]]
    for key in ("out", "audit", "title", "artist"):
        if a.get(key):
            args += ["--" + key, str(a[key])]
    for key in ("cut", "intro", "offset", "size", "tracking", "spin", "lrc-shift"):
        if a.get(key) is not None:
            args += ["--" + key, str(a[key])]
    for key in ("close", "wide", "gamma"):
        if a.get(key):
            args += ["--" + key, *map(str, a[key])]
    if a.get("force"):
        args.append("--force")
    if a.get("carry"):
        args.append("--carry")
    if a.get("no_flash"):
        args.append("--no-flash")
    code, out = _wota(args, a.get("workdir"))
    return _ok(out) if code == 0 else _err(out or f"wota render failed ({code})")


def tool_verify(a: dict) -> dict:
    args = ["verify", "--plan", a["plan"]]
    for key in ("out", "audit"):
        if a.get(key):
            args += ["--" + key, str(a[key])]
    code, out = _wota(args, a.get("workdir"))
    return _ok(out) if code == 0 else _err(out or f"wota verify failed ({code})")


def tool_cleanup(a: dict) -> dict:
    args = ["clean"]
    for key in ("plan", "out"):
        if a.get(key):
            args += ["--" + key, str(a[key])]
    code, out = _wota(args, a.get("workdir"))
    return _ok(out) if code == 0 else _err(out or f"wota cleanup failed ({code})")


def _bridge_session(call_name: str, arguments: dict) -> tuple[bool, str]:
    """Call an existing Adobe bridge tool over its local stdio JSON-RPC."""
    bridge = Path(os.environ.get("WOTA_ADOBE_BRIDGE", str(SKILL_DIR / "adobe-local.cjs")))
    if call_name != "adobe_status" and not os.environ.get("WOTA_ADOBE_BRIDGE"):
        return False, "请先按 ADOBE.md 在独立目录配置 WOTA_ADOBE_BRIDGE，或直接使用 adobe_local"
    if not bridge.is_file():
        return False, f"找不到现有 Adobe bridge：{bridge}（设置 WOTA_ADOBE_BRIDGE 后重试；PR/AE 操作仍由 adobe_local 负责）"
    node = os.environ.get("WOTA_NODE") or shutil.which("node")
    if not node:
        return False, "找不到 Node.js；设置 WOTA_NODE 或直接使用已有 adobe_local MCP"
    proc = subprocess.Popen([node, str(bridge)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="replace", bufsize=1)
    try:
        def send(obj):
            proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "wota-local", "version": "1.3.0"}}})
        proc.stdout.readline()
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": call_name, "arguments": arguments}})
        line = proc.stdout.readline()
        data = json.loads(line) if line.strip() else {}
        result = data.get("result", {})
        text = "\n".join(c.get("text", "") for c in result.get("content", []) if isinstance(c, dict))
        return (not result.get("isError")), text or json.dumps(data, ensure_ascii=False)
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def tool_premiere(a: dict) -> dict:
    action = a.get("action", "status")
    if action == "status":
        ok, text = _bridge_session("adobe_status", {})
    elif action == "assemble":
        ok, text = _bridge_session("adobe_assemble", {"host": a.get("host", "pr"), "files": a.get("files", [])})
    elif action == "render":
        ok, text = _bridge_session("ae_render", {"project": a["project"]})
    elif action == "open_project":
        ok, text = _bridge_session("pr_open_project", {"project": a["project"]})
    elif action == "preview_status":
        ok, text = _bridge_session("pr_preview_status", {"project": a["project"]})
    else:
        return _err("action 须为 status / assemble / render / open_project / preview_status")
    return _ok(text) if ok else _err(text)


TOOLS = [
    {
        "name": "wota_inspect",
        "description": "准备：探测素材、并行对音、一次全片缩略解码、起手/切点/裁框建议，生成 work/plan.json 与 work/plan.jpg。替代 wota.py prepare。",
        "inputSchema": {"type": "object", "required": ["video", "music", "lrc", "frames"], "properties": {
            "video": {"type": "string"}, "music": {"type": "string"}, "lrc": {"type": "string"},
            "frames": {"type": "integer"}, "work": {"type": "string"}, "out": {"type": "string"},
            "workdir": {"type": "string"}, "ffmpeg": {"type": "string"}, "font": {"type": "string"},
            "title": {"type": "string"}, "artist": {"type": "string"}, "carry": {"type": "boolean"}}},
        "handler": tool_inspect,
    },
    {
        "name": "wota_sync",
        "description": "仅运行完整歌曲搜索/多窗对音/漂移与低置信度检查，返回紧凑摘要。",
        "inputSchema": {"type": "object", "required": ["video", "music", "frames"], "properties": {
            "video": {"type": "string"}, "music": {"type": "string"}, "frames": {"type": "integer"},
            "workdir": {"type": "string"}, "ffmpeg": {"type": "string"}, "json_out": {"type": "string"}}},
        "handler": tool_sync,
    },
    {
        "name": "wota_layers",
        "description": "生成或复用专辑封面/半张旋转 CD/歌词透明动画层，输出到 result/layers。",
        "inputSchema": {"type": "object", "required": ["plan"], "properties": {
            "plan": {"type": "string"}, "out": {"type": "string"}, "workdir": {"type": "string"}}},
        "handler": tool_layers,
    },
    {
        "name": "wota_render",
        "description": "统一合成：按图层/编码缓存决定复用或渲染一次正式成片，自动抽帧、按需运行指定的审计脚本 并做补充验收。",
        "inputSchema": {"type": "object", "required": ["plan"], "properties": {
            "plan": {"type": "string"}, "out": {"type": "string"}, "audit": {"type": "string"},
            "workdir": {"type": "string"}, "force": {"type": "boolean"}, "cut": {"type": "integer"}, "intro": {"type": "integer"},
            "offset": {"type": "number"}, "close": {"type": "array", "items": {"type": "integer"}},
            "wide": {"type": "array", "items": {"type": "integer"}}, "gamma": {"type": "array", "items": {"type": "number"}},
            "title": {"type": "string"}, "artist": {"type": "string"}, "size": {"type": "integer"}, "tracking": {"type": "integer"},
            "spin": {"type": "number"}, "lrc-shift": {"type": "number"}, "carry": {"type": "boolean"}, "no_flash": {"type": "boolean"}}},
        "handler": tool_render,
    },
    {
        "name": "wota_verify",
        "description": "对已有成片重跑指定的审计脚本 与补充验收（规格、淡出包络、LRC、黑边）。",
        "inputSchema": {"type": "object", "required": ["plan"], "properties": {
            "plan": {"type": "string"}, "out": {"type": "string"}, "audit": {"type": "string"}, "workdir": {"type": "string"}}},
        "handler": tool_verify,
    },
    {
        "name": "wota_cleanup",
        "description": "仅清理已知临时文件（final.part.mp4/layers.tmp/work/*.tmp），保留成片、分层、验收资料与依赖。",
        "inputSchema": {"type": "object", "properties": {"plan": {"type": "string"}, "out": {"type": "string"}, "workdir": {"type": "string"}}},
        "handler": tool_cleanup,
    },
    {
        "name": "wota_premiere",
        "description": "可选：把独立工程/新建序列/分层导入/预览请求转发给现有 adobe_local（AdobeBridge）MCP；仅在显式调用时启动 Adobe 工具。",
        "inputSchema": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["status", "assemble", "render", "open_project", "preview_status"]},
            "host": {"type": "string", "enum": ["pr", "ae"]}, "files": {"type": "array", "items": {"type": "string"}},
            "project": {"type": "string"}}},
        "handler": tool_premiere,
    },
]


def main() -> int:
    by_name = {t["name"]: t for t in TOOLS}
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            q = json.loads(line)
        except Exception:
            continue
        method = q.get("method")
        qid = q.get("id")
        if qid is None:
            continue  # notifications (initialized etc.) need no reply
        if method == "initialize":
            result = {"protocolVersion": q.get("params", {}).get("protocolVersion", "2024-11-05"),
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "wota-local", "version": "1.3.0"}}
        elif method == "tools/list":
            result = {"tools": [{k: t[k] for k in ("name", "description", "inputSchema")} for t in TOOLS]}
        elif method == "tools/call":
            params = q.get("params", {})
            tool = by_name.get(params.get("name"))
            if not tool:
                result = {"isError": True, "content": [{"type": "text", "text": "Unknown tool"}]}
            else:
                try:
                    result = tool["handler"](params.get("arguments", {}) or {})
                except Exception as exc:
                    result = {"isError": True, "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}]}
        elif method == "ping":
            result = {}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": qid, "error": {"code": -32601, "message": "Unknown method"}}) + "\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": qid, "result": result}, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
