"""Quota readers and task adapters for Codex and Antigravity."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import uuid

DEFAULTS = {
    "codex": ["astra-medium=gpt-6.3-astra:medium", "astra-low=gpt-6.3-astra:low",
              "sol-high=gpt-6.2-sol:high"],
    "antigravity": ["carbon-medium=gemini-4-carbon-medium:medium",
                    "neon-high=gemini-4-neon-high:high",
                    "helium-medium=gemini-helium-medium:medium"],
}


AGY_HOME_VOLUME = "subscription-measurement-agy-home"
AGY_QUOTA_READS = 8
# 毎回空のホームに認証情報だけを写し、前の課題の会話記録を見せない。
AGY_ENTRY = """
set -eu
d=.gemini/antigravity-cli
mkdir -p "$HOME/$d"
for f in antigravity-oauth-token-unified antigravity-oauth-token-unified-session installation_id; do
  cp "/auth/$d/$f" "$HOME/$d/$f"
done
cp -r /auth/.gemini/config "$HOME/.gemini/config"
rc=0
agy "$@" || rc=$?
if [ -d /transcript ]; then
  find "$HOME/$d/brain" -name transcript_full.jsonl -not -path '*/chunks/*' | while read -r f; do
    cp "$f" "/transcript/$(echo "${f#"$HOME/$d/brain/"}" | cut -d/ -f1).jsonl"
  done
fi
exit $rc
"""

CODEX_ENTRY = """
set -eu
mkdir -p "$HOME/.codex"
cp /auth/auth.json "$HOME/.codex/auth.json"
chmod 600 "$HOME/.codex/auth.json"
exec /opt/codex-bin/codex "$@"
"""


def codex_command(image, workdir=None, name=None):
    """codex の起動コマンド。image があれば、作業コピーだけを見せたコンテナで動かす。"""
    if not image:
        return ["codex"]
    binary = shutil.which("codex")
    if not binary:
        raise RuntimeError("codex not found")
    bin_dir = Path(binary).resolve().parent
    auth_file = Path.home() / ".codex" / "auth.json"
    cmd = ["docker", "run", "--rm", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges",
           "--user", f"{os.getuid()}:{os.getgid()}",
           "-v", f"{bin_dir}:/opt/codex-bin:ro",
           "-v", f"{auth_file}:/auth/auth.json:ro",
           "--tmpfs", f"/home/bench:exec,mode=700,uid={os.getuid()},gid={os.getgid()}"]
    if name:
        cmd += ["--name", name]
    if workdir:
        cmd += ["-v", f"{Path(workdir).resolve()}:/work"]
    return cmd + [image, "sh", "-c", CODEX_ENTRY, "codex"]


def agy_command(image, workdir=None, name=None):
    """agy の起動コマンド。image があれば、作業コピーだけを見せたコンテナで動かす。"""
    if not image:
        return ["agy"]
    binary = shutil.which("agy")
    if not binary:
        raise RuntimeError("agy not found")
    cmd = ["docker", "run", "--rm", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges",
           "--user", f"{os.getuid()}:{os.getgid()}",
           "-v", f"{Path(binary).resolve()}:/usr/local/bin/agy:ro",
           "--tmpfs", f"/home/bench:exec,mode=700,uid={os.getuid()},gid={os.getgid()}",
           "-v", f"{AGY_HOME_VOLUME}:/auth:ro"]
    if name:
        cmd += ["--name", name]
    if workdir:
        workdir = Path(workdir).resolve()
        transcript = workdir.with_name(workdir.name + "-transcript")
        transcript.mkdir(exist_ok=True)
        cmd += ["-v", f"{workdir}:/work", "-v", f"{transcript}:/transcript"]
    return cmd + [image, "sh", "-c", AGY_ENTRY, "agy"]


def codex_limits(timeout):
    with subprocess.Popen(["codex", "app-server"], text=True, encoding="utf-8",
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        timer = threading.Timer(timeout, proc.kill)
        timer.start()

        def send(method, request_id=None, params=None):
            message = {"method": method}
            if request_id is not None:
                message.update(id=request_id, params=params)
            print(json.dumps(message), file=proc.stdin, flush=True)

        try:
            send("initialize", 1, {"clientInfo": {"name": "quota_check", "version": "1"}})
            for line in proc.stdout:
                reply = json.loads(line)
                if "error" in reply:
                    raise RuntimeError("Codex quota request failed")
                if reply.get("id") == 1:
                    send("initialized")
                    send("account/rateLimits/read", 2, {})
                elif reply.get("id") == 2:
                    return reply["result"]["rateLimits"]
            raise RuntimeError("Codex exited before returning limits or timed out")
        finally:
            timer.cancel()
            proc.kill()


def read_quota(provider, timeout, agy_image=None):
    if provider == "codex":
        limits = codex_limits(timeout)
        windows = {v["windowDurationMins"]: v for v in
                   (limits.get("primary"), limits.get("secondary")) if v}
        week, short = windows[10080], windows[300]
        return {"seven_day": week["usedPercent"], "five_hour": short["usedPercent"],
                "reset": week.get("resetsAt"), "short_reset": short.get("resetsAt")}

    # サーバーは新旧の値を不規則に返す。利用率は使うほど増えるため、最大値を最新とみなす。
    with ThreadPoolExecutor(AGY_QUOTA_READS) as pool:
        readings = list(pool.map(lambda _: antigravity_limits(timeout, agy_image),
                                 range(AGY_QUOTA_READS)))
    return latest_reading(readings)


def antigravity_limits(timeout, image):
    output = subprocess.check_output(
        agy_command(image) + ["usage", "--json"], timeout=timeout)
    groups = json.loads(output)["command"]["data"]["groups"]
    group = next((g for g in groups if g["name"] == "Gemini Models"), None)
    if group is None:
        raise RuntimeError("Gemini Models quota unavailable")
    windows = {b["window"]: b for b in group["buckets"]}
    week, short = windows["weekly"], windows["5h"]
    return {"seven_day": 100 * (1 - week["remaining_fraction"]),
            "five_hour": 100 * (1 - short["remaining_fraction"]),
            "reset": week.get("reset_time"), "short_reset": short.get("reset_time")}


def latest_reading(readings):
    latest = {}
    for value, reset in (("seven_day", "reset"), ("five_hour", "short_reset")):
        newest = max(r[reset] or "" for r in readings)
        latest[value] = max(r[value] for r in readings if (r[reset] or "") == newest)
        latest[reset] = newest or None
    return latest


def parse_result(provider, stdout):
    if provider == "codex":
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        if any(event.get("type") == "turn.failed" for event in events):
            return {"error": "Codex turn failed"}
        turns = [event for event in events if event.get("type") == "turn.completed"]
        if len(turns) != 1:
            return {"error": "expected one completed Codex turn"}
        usage = turns[0].get("usage") or {}
        cached = usage.get("cached_input_tokens")
        inputs = usage.get("input_tokens")
        if inputs is not None and cached is not None:
            inputs -= cached
        return {"input_tokens": inputs, "cache_read_input_tokens": cached,
                "output_tokens": usage.get("output_tokens"), "num_turns": 1}

    result = json.loads(stdout)
    if result.get("status") != "SUCCESS":
        return {"error": "Antigravity task failed"}
    usage = result.get("usage") or {}
    return {"input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_read_input_tokens": usage.get("cache_read_tokens"),
            "num_turns": result.get("num_turns")}


def run_task(args, config, task, workdir):
    prompt = task["prompt"].read_text(encoding="utf-8")
    container = None
    if args.provider == "codex":
        if args.codex_image:
            container = f"codex-bench-{uuid.uuid4().hex[:12]}"
        cmd = codex_command(args.codex_image, workdir, container)
        sandbox_args = (["--dangerously-bypass-approvals-and-sandbox"]
                        if args.codex_image else ["--sandbox", "workspace-write"])
        cmd += ["exec", "--json", "--ephemeral", "--skip-git-repo-check",
                *sandbox_args, "--ignore-rules", "--ignore-user-config",
                "--model", config["model"], "-c",
                "model_reasoning_effort=" + json.dumps(config["effort"]), prompt]
    else:
        if args.agy_image:
            container = f"agy-bench-{uuid.uuid4().hex[:12]}"
        cmd = agy_command(args.agy_image, workdir, container)
        if args.agy_image:
            cmd.append("--dangerously-skip-permissions")
        cmd += ["--mode", "accept-edits", "--output-format", "json",
                "--model", config["model"], "--effort", config["effort"], "-p", prompt]
    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=workdir, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=args.task_timeout)
    except subprocess.TimeoutExpired:
        if container:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        raise
    if args.provider == "codex" and args.codex_image:
        workdir = Path(workdir).resolve()
        workdir.with_name(workdir.name + "-codex.jsonl").write_text(
            proc.stdout, encoding="utf-8")
        if proc.stderr:
            workdir.with_name(workdir.name + "-codex.stderr").write_text(
                proc.stderr, encoding="utf-8")
    try:
        result = parse_result(args.provider, proc.stdout)
    except (ValueError, AttributeError, TypeError):
        result = {"error": "invalid CLI JSON response"}
    result.update(returncode=proc.returncode, wall_seconds=time.monotonic() - started)
    return result
