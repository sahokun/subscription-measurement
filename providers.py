"""Quota readers and task adapters for Codex and Antigravity."""

import json
import subprocess
import threading
import time

DEFAULTS = {
    "codex": ["astra-medium=gpt-6.3-astra:medium", "astra-low=gpt-6.3-astra:low",
              "sol-high=gpt-6.2-sol:high"],
    "antigravity": ["carbon-medium=gemini-4-carbon-medium:medium",
                    "neon-high=gemini-4-neon-high:high",
                    "helium-medium=gemini-helium-medium:medium"],
}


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


def read_quota(provider, timeout):
    if provider == "codex":
        limits = codex_limits(timeout)
        windows = {v["windowDurationMins"]: v for v in
                   (limits.get("primary"), limits.get("secondary")) if v}
        week, short = windows[10080], windows[300]
        return {"seven_day": week["usedPercent"], "five_hour": short["usedPercent"],
                "reset": week.get("resetsAt"), "short_reset": short.get("resetsAt")}

    output = subprocess.check_output(["agy", "usage", "--json"], timeout=timeout)
    groups = json.loads(output)["command"]["data"]["groups"]
    group = next((g for g in groups if g["name"] == "Gemini Models"), None)
    if group is None:
        raise RuntimeError("Gemini Models quota unavailable")
    windows = {b["window"]: b for b in group["buckets"]}
    week, short = windows["weekly"], windows["5h"]
    return {"seven_day": 100 * (1 - week["remaining_fraction"]),
            "five_hour": 100 * (1 - short["remaining_fraction"]),
            "reset": week.get("reset_time"), "short_reset": short.get("reset_time")}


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
    if args.provider == "codex":
        cmd = ["codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check",
               "--sandbox", "workspace-write", "--ignore-rules", "--ignore-user-config",
               "--model", config["model"], "-c",
               "model_reasoning_effort=" + json.dumps(config["effort"]), prompt]
    else:
        cmd = ["agy", "--mode", "accept-edits", "--output-format", "json",
               "--model", config["model"], "--effort", config["effort"], "-p", prompt]
    started = time.monotonic()
    proc = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=args.task_timeout)
    try:
        result = parse_result(args.provider, proc.stdout)
    except (ValueError, AttributeError, TypeError):
        result = {"error": "invalid CLI JSON response"}
    result.update(returncode=proc.returncode, wall_seconds=time.monotonic() - started)
    return result
