"""Run ordered read-only checks from a JSON array. Python 3.10+."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
FLAGS = {
    "beats": "--fps --count --first --previous --bpm --next --pin --select --point "
             "--observe --origin --accent --bracket --music-in --total --grid",
    "handoff": "--source --action --heard --cut --title --min-read --require-full --cover --hide",
    "attacks": "--fps --target --radius-ms --band --origin --music-in --total --stream",
}


def check(pair):
    index, job = pair
    row = {"id": index, "tool": None, "ok": False}
    try:
        if not isinstance(job, dict):
            raise ValueError("每项须为对象，含 tool、args，可选 id")
        row.update(id=job.get("id", index), tool=job.get("tool"))
        if job.keys() - {"id", "tool", "args"}:
            raise ValueError("每项只接受 id、tool、args")
        tool, args = row["tool"], job.get("args")
        if not isinstance(tool, str) or tool not in FLAGS:
            raise ValueError("tool 只接受 beats、handoff、attacks")
        if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
            raise ValueError("args 须为字符串数组，每个参数单独一项")
        # argparse accepts abbreviated long options and --flag=value.
        allowed = FLAGS[tool].split()
        for arg in args:
            if arg.startswith("-") and arg.partition("=")[0] not in allowed:
                raise ValueError(f"批处理不允许此选项或缩写 {arg!r}")
        cmd = [sys.executable, "-E", "-s", "-B", "-X", "utf8",
               str(ROOT / (tool + ".py")), *args]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", timeout=120)
        row["returncode"] = proc.returncode
        if proc.stderr:
            row["stderr"] = proc.stderr
        if proc.stdout:
            try:
                row["result"] = json.loads(proc.stdout)
            except ValueError:
                row["stdout"] = proc.stdout
                raise
        if proc.returncode or "result" not in row:
            row["error"] = proc.stderr.strip() or ("交接条件冲突，见 result.issues" if tool=="handoff" and proc.returncode==1 and "result" in row else f"退出码 {proc.returncode}，未正常返回 JSON")
        else:
            row["ok"] = True
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    return row


def main():
    parser = argparse.ArgumentParser(description="按顺序批量核对只读任务，音频只用本地 PCM WAV。",
        epilog='示例 [{"id":"A","tool":"beats","args":["--fps","30","--count","8","--first","0","--bpm","120"]}]')
    parser.add_argument("jobs", nargs="?", default="-", help="UTF-8 JSON 数组，默认从标准输入读取")
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=3)
    opts = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read() if opts.jobs == "-" else Path(opts.jobs).read_bytes()
        jobs = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(jobs, list) or not jobs:
            raise ValueError("顶层须为非空任务数组")
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    with ThreadPoolExecutor(max_workers=opts.workers) as pool:
        results = list(pool.map(check, enumerate(jobs)))
    ok = all(row["ok"] for row in results)
    print(json.dumps({"ok": ok, "results": results}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
