#!/usr/bin/env python3
"""Claude subscription quota measurement runner.

Safety design:
  - Default is --dry-run: prints the plan and never invokes `claude`.
  - Real runs require BOTH --execute and --i-understand-this-burns-quota.
  - --mock simulates usage readings and results without invoking `claude`.

A "block" is one configuration (model x effort) running every selected task
once. Usage is read before/after each block (default) or each task
(--measure run). Block mode gives one larger delta per configuration, which
is more accurate at 0.1% reading resolution.
"""

import argparse
import providers
import csv
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent
TASKS_DIR = KIT_DIR / "tasks"

DEFAULT_CONFIGS = [
    ("opus-medium", "claude-opus-5-6", "medium"),
    ("opus-high", "claude-opus-5-6", "high"),
    ("sonnet-high", "claude-sonnet-5-6", "high"),
]
EFFORTS = ["low", "medium", "high", "xhigh", "max"]

CSV_FIELDS = [
    "record_type", "timestamp", "run_id", "block_id", "config", "model",
    "effort", "task", "repeat", "mock", "double_quota",
    "seven_day_before", "seven_day_after", "seven_day_delta",
    "five_hour_before", "five_hour_after", "five_hour_delta",
    "usage_source", "input_tokens", "output_tokens",
    "cache_creation_input_tokens", "cache_read_input_tokens",
    "total_cost_usd", "duration_s", "num_turns", "success",
    "test_returncode", "error", "provider", "single_model", "model_valid",
]


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def discover_tasks(selected=None):
    tasks = []
    for path in sorted(TASKS_DIR.iterdir()):
        if not path.is_dir():
            continue
        if selected and path.name not in selected:
            continue
        prompt = path / "prompt.md"
        fixture = path / "fixture"
        tests = sorted((path / "tests").glob("test_*.py"))
        if not prompt.exists() or not fixture.is_dir() or not tests:
            raise SystemExit(f"task {path.name} is incomplete (prompt/fixture/tests)")
        tasks.append({"name": path.name, "prompt": prompt, "fixture": fixture,
                      "tests": tests})
    if selected:
        missing = set(selected) - {t["name"] for t in tasks}
        if missing:
            raise SystemExit(f"unknown task(s): {', '.join(sorted(missing))}")
    if not tasks:
        raise SystemExit("no tasks selected")
    return tasks


def parse_configs(specs):
    if not specs:
        return [{"name": n, "model": m, "effort": e} for n, m, e in DEFAULT_CONFIGS]
    configs = []
    for spec in specs:
        # format: name=model:effort  or  model:effort
        if "=" in spec:
            name, rest = spec.split("=", 1)
        else:
            name, rest = None, spec
        if ":" not in rest:
            raise SystemExit(f"--config must be [name=]model:effort, got {spec!r}")
        model, effort = rest.rsplit(":", 1)
        if effort not in EFFORTS:
            raise SystemExit(f"effort must be one of {EFFORTS}, got {effort!r}")
        name = name or f"{model}-{effort}"
        if not model or not re.fullmatch(r"[\w.-]+", name) or any(c["name"] == name for c in configs):
            raise SystemExit(f"invalid or duplicate configuration name: {name!r}")
        configs.append({"name": name,
                        "model": model, "effort": effort})
    return configs


# --------------------------------------------------------------------------
# get_usage reading (no model call)
# --------------------------------------------------------------------------

def _find_key(obj, key):
    """Recursively find the first value for `key` in nested dicts/lists."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for value in obj.values():
            found = _find_key(value, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_key(item, key)
            if found is not None:
                return found
    return None


def _window_percent(rate_limits, window):
    """Extract precise utilization for a window, tolerating shape variants."""
    if not isinstance(rate_limits, dict):
        return None
    entry = rate_limits.get(window)
    if isinstance(entry, dict):
        for key in ("utilization_precise", "utilization", "used_percent"):
            value = entry.get(key)
            if isinstance(value, (int, float)):
                return float(value)
    return None


def parse_usage_response(payload):
    """Pull seven_day/five_hour percents and as_of out of a control_response."""
    rate_limits = _find_key(payload, "rate_limits")
    return {
        "seven_day": _window_percent(rate_limits, "seven_day"),
        "five_hour": _window_percent(rate_limits, "five_hour"),
        "reset": _find_key((rate_limits or {}).get("seven_day"), "resets_at"),
        "as_of": _find_key(payload, "as_of"),
        "subscription_type": _find_key(payload, "subscription_type"),
        "raw": payload,
    }


def read_usage(claude_bin, timeout=60):
    """Send one get_usage control request; return parsed dict or raise."""
    request_id = str(uuid.uuid4())
    request = {
        "type": "control_request",
        "request_id": request_id,
        "request": {"subtype": "get_usage", "skip_behaviors": True},
    }
    cmd = [claude_bin, "-p", "--input-format", "stream-json",
           "--output-format", "stream-json", "--verbose", "--strict-mcp-config"]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
    lines = queue.Queue()

    def reader():
        try:
            for line in proc.stdout:
                lines.put(line)
        except Exception:
            pass
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    try:
        proc.stdin.write(json.dumps(request) + "\n")
        proc.stdin.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                line = lines.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                break
            if line is None:
                break
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("type") == "control_response":
                response = obj.get("response", {})
                if response.get("request_id") not in (None, request_id):
                    continue
                if response.get("subtype") == "error" or response.get("error"):
                    raise RuntimeError(f"get_usage error: {response}")
                return parse_usage_response(obj)
        raise RuntimeError("get_usage: no control_response before timeout")
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def read_usage_fresh(claude_bin, previous_as_of, timeout, poll_seconds=10):
    """Read usage, waiting until as_of advances past the previous reading.

    The server-side as_of updates every 60-90s, so an immediate re-read can
    return the pre-run value. Returns (reading, waited_seconds).
    """
    started = time.time()
    reading = read_usage(claude_bin)
    if previous_as_of is None:
        return reading, 0.0
    # The first sample after a long task can still describe mid-task usage.
    previous_as_of = max(str(previous_as_of), str(reading.get("as_of") or ""))
    while (reading.get("as_of") is not None
           and str(reading["as_of"]) <= str(previous_as_of)
           and time.time() - started < timeout):
        time.sleep(poll_seconds)
        reading = read_usage(claude_bin)
    if not reading.get("as_of") or str(reading["as_of"]) <= str(previous_as_of):
        raise RuntimeError("利用率の更新を確認できません")
    return reading, time.time() - started


def manual_usage(label):
    print(f"[manual] /usage を開いて {label} の週間枠%（と5時間枠%）を確認してください。")
    seven = input("  seven_day % (例 42.0): ").strip()
    five = input("  five_hour % (不明なら空欄): ").strip()
    if not seven or not 0 <= float(seven) <= 100 or (five and not 0 <= float(five) <= 100):
        raise ValueError("利用率は0〜100で入力してください")
    return {
        "seven_day": float(seven),
        "five_hour": float(five) if five else None,
        "as_of": None,
        "subscription_type": None,
        "raw": None,
    }


def get_reading(args, label, previous_as_of=None):
    """Return (reading, source). Falls back to manual entry when allowed."""
    if args.manual_usage:
        return manual_usage(label), "manual"
    try:
        if args.provider != "claude":
            if previous_as_of is not None:
                time.sleep(args.settle_seconds)
            reading = providers.read_quota(
                args.provider, args.usage_timeout, args.agy_image)
            if not all(0 <= reading[key] <= 100 for key in ("seven_day", "five_hour")):
                raise ValueError("invalid quota percentage")
            reading["as_of"] = now_iso()
            return reading, args.provider
        reading, waited = read_usage_fresh(
            args.claude_bin, previous_as_of, args.usage_timeout)
        if not reading["as_of"] or reading["seven_day"] is None:
            raise RuntimeError("seven_day or as_of missing in response")
        if waited:
            print(f"  (as_of 更新待ち {waited:.0f}s)")
        window = _find_key(reading["raw"], "rate_limits")["seven_day"]
        source = "get_usage" if isinstance(window.get("utilization_precise"), (float, int)) else "coarse"
        return reading, source
    except Exception as exc:
        print(f"  利用率取得失敗: {exc}", file=sys.stderr)
        if args.no_manual_fallback or not sys.stdin.isatty():
            raise
        return manual_usage(label), "manual-fallback"


# --------------------------------------------------------------------------
# Task execution
# --------------------------------------------------------------------------

def parse_stream_result(stdout_text):
    """Extract the final result message fields from stream-json output."""
    result = None
    for line in stdout_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") == "result":
            result = obj
    if result is None:
        return {"error": "no result message in stream-json output"}
    usage = result.get("usage") or {}
    cache_creation = usage.get("cache_creation") or {}
    model_usage = result.get("modelUsage") or {}
    return {
        "total_cost_usd": result.get("total_cost_usd"),
        "duration_ms": result.get("duration_ms"),
        "num_turns": result.get("num_turns"),
        "is_error": result.get("is_error"),
        "session_id": result.get("session_id"),
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
        "ephemeral_1h_input_tokens": cache_creation.get("ephemeral_1h_input_tokens"),
        "ephemeral_5m_input_tokens": cache_creation.get("ephemeral_5m_input_tokens"),
        "model_usage": model_usage,
        "result_text": (result.get("result") or "")[:2000],
    }


def run_tests(task, workdir, timeout=120):
    """Run the task's hidden tests against the agent's workdir."""
    env = dict(os.environ)
    env["WORKDIR"] = str(workdir)
    outputs = []
    for test_file in task["tests"]:
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover",
             "-s", str(test_file.parent), "-p", test_file.name, "-v"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=env, timeout=timeout)
        outputs.append(proc.stdout + proc.stderr)
        if proc.returncode != 0:
            return False, proc.returncode, "\n".join(outputs)[-4000:]
    return True, 0, "\n".join(outputs)[-4000:]


def matches_model(row):
    usage = row.get("model_usage")
    return isinstance(usage, dict) and set(usage) == {row["model"]}


def run_claude_task(args, config, task, workdir):
    prompt = task["prompt"].read_text(encoding="utf-8")
    cmd = [args.claude_bin, "-p", prompt,
           "--model", config["model"],
           "--effort", config["effort"],
           "--output-format", "stream-json", "--verbose",
           "--strict-mcp-config", "--no-session-persistence",
           "--permission-mode", args.permission_mode,
           "--max-turns", str(args.max_turns)]
    env = dict(os.environ)
    # CLAUDE_CODE_EFFORT_LEVEL overrides --effort, so pin it to the same value
    # to make the effective effort unambiguous.
    env["CLAUDE_CODE_EFFORT_LEVEL"] = config["effort"]
    if args.single_model:
        env["CLAUDE_CODE_DISABLE_ADVISOR_TOOL"] = "1"
        cmd.extend(["--setting-sources", "project,local",
                    "--disallowedTools", "Agent", "Task",
                    "--append-system-prompt",
                    "Work independently. Do not delegate or consult other models."])
    started = time.time()
    proc = subprocess.run(cmd, cwd=str(workdir), env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=args.task_timeout)
    elapsed = time.time() - started
    parsed = parse_stream_result(proc.stdout)
    parsed["returncode"] = proc.returncode
    parsed["stderr_tail"] = proc.stderr[-2000:]
    parsed["wall_seconds"] = elapsed
    return parsed


# --------------------------------------------------------------------------
# Mock simulation (never invokes claude)
# --------------------------------------------------------------------------

MOCK_DELTAS = {  # seven_day % per task, illustrative only
    "opus-medium": 0.18, "opus-high": 0.24, "sonnet-high": 0.22,
}
MOCK_TOKENS = {
    "opus-medium": (4000, 6000, 30000, 120000, 0.42),
    "opus-high": (4500, 9000, 32000, 150000, 0.58),
    "sonnet-high": (5000, 8000, 34000, 170000, 0.38),
}


class MockMeter:
    def __init__(self):
        self.seven_day = 40.0
        self.five_hour = 10.0

    def read(self):
        return {"seven_day": round(self.seven_day, 1),
                "five_hour": round(self.five_hour, 1),
                "as_of": now_iso(), "subscription_type": "mock", "raw": None}

    def burn(self, config_name):
        delta = MOCK_DELTAS.get(config_name, 0.2)
        self.seven_day += delta
        self.five_hour += delta * 6
        return delta


# --------------------------------------------------------------------------
# Recording
# --------------------------------------------------------------------------

class Recorder:
    def __init__(self, jsonl_path, csv_path):
        self.jsonl_path = jsonl_path
        self.csv_path = csv_path
        jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        self._csv_new = not csv_path.exists() or csv_path.stat().st_size == 0

        if not self._csv_new:
            with csv_path.open(encoding="utf-8", newline="") as fh:
                if next(csv.reader(fh), None) != CSV_FIELDS:
                    raise SystemExit("CSV の列が異なります。別の --out を指定してください")

    def record(self, row):
        with open(self.jsonl_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        with open(self.csv_path, "a", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS,
                                    extrasaction="ignore")
            if self._csv_new:
                writer.writeheader()
                self._csv_new = False
            writer.writerow(row)


def delta(after, before):
    if after is None or before is None:
        return None
    if not 0 <= before <= after <= 100:
        return None
    return round(after - before, 4)


def short_delta(after, before):
    if before.get("short_reset") and before["short_reset"] != after.get("short_reset"):
        return None
    return delta(after["five_hour"], before["five_hour"])


def weekly_delta(after, before):
    if before.get("reset") and after.get("reset") and before["reset"] != after["reset"]:
        return None
    return delta(after["seven_day"], before["seven_day"])


# --------------------------------------------------------------------------
# Main flow
# --------------------------------------------------------------------------

def build_plan(args, configs, tasks):
    plan = []
    for repeat in range(1, args.blocks + 1):
        block_configs = list(configs)
        if args.shuffle:
            random.Random(args.seed + repeat).shuffle(block_configs)
        for config in block_configs:
            plan.append({"config": config, "repeat": repeat, "tasks": tasks})
    return plan


def print_plan(args, plan):
    total_tasks = sum(len(b["tasks"]) for b in plan)
    print(f"=== 測定プラン {args.provider} ===")
    print(f"モード: {'mock' if args.mock else 'dry-run' if not args.execute else 'EXECUTE'}")
    print(f"測定単位: {'ブロック（構成ごと）' if args.measure == 'block' else 'タスクごと'}")
    print(f"ブロック数: {len(plan)} / タスク実行総数: {total_tasks}")
    for block in plan:
        c = block["config"]
        names = ", ".join(t["name"] for t in block["tasks"])
        print(f"  repeat{block['repeat']} {c['name']} "
              f"({c['model']} / effort={c['effort']}): {names}")
    print(f"記録先: {args.out} (.jsonl / .csv)")
    print(f"単一モデル検査: {args.single_model}")
    if args.provider == "codex":
        print(f"codex の実行環境: {args.codex_image or 'ホスト'}")
    if args.provider == "antigravity":
        print(f"agy の実行環境: {args.agy_image or 'ホスト'}")
    print(f"2倍補正: {args.double_quota}")


def execute(args, plan):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    out_base = Path(args.out) if args.out else KIT_DIR / "results" / f"run-{stamp}"
    if args.mock and not args.out:
        out_base = KIT_DIR / "results" / f"mock-{stamp}"
    recorder = Recorder(out_base.with_suffix(".jsonl"), out_base.with_suffix(".csv"))
    runs_dir = KIT_DIR / "results" / f"work-{stamp}"
    meter = MockMeter() if args.mock else None
    double = args.double_quota == "yes"

    if not args.mock:
        binary = {"claude": args.claude_bin, "codex": "codex", "antigravity": "agy"}[args.provider]
        version = subprocess.run([binary, "--version"],
                                 capture_output=True, text=True)
        print(f"{binary} version: {version.stdout.strip() or version.stderr.strip()}")

    if args.idle_check_seconds > 0 and not args.mock:
        print(f"背景消費チェック: {args.idle_check_seconds}s 待機して枠の動きを見ます")
        first, _ = get_reading(args, "idle-check 開始")
        time.sleep(args.idle_check_seconds)
        second, _ = get_reading(args, "idle-check 終了", first.get("as_of"))
        moved = delta(second["seven_day"], first["seven_day"])
        print(f"  待機中の週間枠変化: {moved}%")
        if moved:
            print("  警告: 背景で枠が消費されています。並行利用を止めてから測ってください。",
                  file=sys.stderr)

    for block in plan:
        config = block["config"]
        block_id = f"{stamp}-{config['name']}-r{block['repeat']}"
        print(f"\n=== ブロック {block_id} ({config['model']} / {config['effort']}) ===")

        block_before = block_source = None
        if args.measure == "block":
            if args.mock:
                block_before, block_source = meter.read(), "mock"
            else:
                block_before, block_source = get_reading(args, f"{block_id} 開始前")
            print(f"  開始前 seven_day={block_before['seven_day']}% "
                  f"five_hour={block_before['five_hour']}% ({block_source})")

        block_valid = True
        for task in block["tasks"]:
            run_id = f"{block_id}-{task['name']}"
            workdir = runs_dir / run_id
            shutil.copytree(task["fixture"], workdir)

            task_before = task_source = None
            if args.measure == "run":
                if args.mock:
                    task_before, task_source = meter.read(), "mock"
                else:
                    task_before, task_source = get_reading(args, f"{run_id} 開始前")

            print(f"  [{task['name']}] 実行中...")
            error = None
            if args.mock:
                meter.burn(config["name"])
                inp, out, cc, cr, cost = MOCK_TOKENS.get(
                    config["name"], (4000, 6000, 30000, 120000, 0.4))
                result = {"input_tokens": inp, "output_tokens": out,
                          "cache_creation_input_tokens": cc,
                          "cache_read_input_tokens": cr,
                          "total_cost_usd": cost, "num_turns": 8,
                          "wall_seconds": 60.0, "is_error": False,
                          "model_usage": {config["model"]: {}}}
                success, test_rc = (task["name"] != "cron-next"
                                    or config["effort"] == "high"), 0
                if not success:
                    test_rc = 1
            else:
                try:
                    run = run_claude_task if args.provider == "claude" else providers.run_task
                    result = run(args, config, task, workdir)
                except subprocess.TimeoutExpired:
                    result, error = {"wall_seconds": args.task_timeout}, "task timeout"
                if result.get("returncode") or result.get("is_error"):
                    error = f"{args.provider} CLI failed"
                try:
                    success, test_rc, test_out = run_tests(task, workdir)
                except subprocess.TimeoutExpired:
                    success, test_rc, test_out = False, None, "test timeout"
                    error = error or test_out
                (workdir / "_test_output.txt").write_text(test_out, encoding="utf-8")
                if result.get("error"):
                    error = result["error"]
                success = success and not error

            row = {
                "provider": args.provider, "record_type": "task", "timestamp": now_iso(),
                "run_id": run_id, "block_id": block_id,
                "config": config["name"], "model": config["model"],
                "effort": config["effort"], "task": task["name"],
                "repeat": block["repeat"], "mock": bool(args.mock),
                "double_quota": double,
                "input_tokens": result.get("input_tokens"),
                "output_tokens": result.get("output_tokens"),
                "cache_creation_input_tokens": result.get("cache_creation_input_tokens"),
                "cache_read_input_tokens": result.get("cache_read_input_tokens"),
                "ephemeral_1h_input_tokens": result.get("ephemeral_1h_input_tokens"),
                "ephemeral_5m_input_tokens": result.get("ephemeral_5m_input_tokens"),
                "total_cost_usd": result.get("total_cost_usd"),
                "duration_s": round(result.get("wall_seconds") or 0, 2),
                "num_turns": result.get("num_turns"),
                "success": success, "test_returncode": test_rc,
                "error": error,
                "model_usage": result.get("model_usage"),
                "workdir": str(workdir.relative_to(KIT_DIR)),
            }

            if args.measure == "run":
                if args.mock:
                    after, source = meter.read(), "mock"
                else:
                    after, source = get_reading(args, f"{run_id} 終了後",
                                                task_before.get("as_of"))
                row.update({
                    "seven_day_before": task_before["seven_day"],
                    "seven_day_after": after["seven_day"],
                    "seven_day_delta": weekly_delta(after, task_before),
                    "five_hour_before": task_before["five_hour"],
                    "five_hour_after": after["five_hour"],
                    "five_hour_delta": short_delta(after, task_before),
                    "usage_source": task_source if task_source not in ("get_usage", "mock") else source,
                })
            row["single_model"] = args.single_model
            if args.single_model:
                row["model_valid"] = matches_model(row)
                if not row["model_valid"]:
                    block_valid = False
                    print(f"モデル不一致または記録欠落: {run_id}", file=sys.stderr)
            recorder.record(row)
            print(f"    success={success} cost=${result.get('total_cost_usd')} "
                  f"time={row['duration_s']}s")

        if args.measure == "block":
            if args.mock:
                after, source = meter.read(), "mock"
            else:
                after, source = get_reading(args, f"{block_id} 終了後",
                                            block_before.get("as_of"))
            block_row = {
                "provider": args.provider, "record_type": "block", "timestamp": now_iso(),
                "run_id": block_id, "block_id": block_id,
                "config": config["name"], "model": config["model"],
                "effort": config["effort"], "task": None,
                "repeat": block["repeat"], "mock": bool(args.mock),
                "double_quota": double,
                "n_tasks": len(block["tasks"]),
                "seven_day_before": block_before["seven_day"],
                "seven_day_after": after["seven_day"],
                "seven_day_delta": weekly_delta(after, block_before),
                "five_hour_before": block_before["five_hour"],
                "five_hour_after": after["five_hour"],
                "five_hour_delta": short_delta(after, block_before),
                "usage_source": block_source if block_source not in ("get_usage", "mock") else source,
            }
            block_row["single_model"] = args.single_model
            if args.single_model:
                block_row["model_valid"] = block_valid
            recorder.record(block_row)
            print(f"  ブロック消費 seven_day Δ={block_row['seven_day_delta']}% "
                  f"five_hour Δ={block_row['five_hour_delta']}%")
            if args.provider == "claude" and (block_row["seven_day_delta"] or 0) < 0.5:
                print("  注意: Δが0.5%未満です。0.1%刻みの読み取り誤差が相対的に"
                      "大きいので、ブロック数（--blocks）を増やすか課題を束ねてください。",
                      file=sys.stderr)

    print(f"\n記録しました: {out_base}.jsonl / {out_base}.csv")
    print(f"集計: python3 aggregate.py {out_base}.jsonl"
          + (" --include-mock" if args.mock else ""))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="サブスク枠消費の測定ランナー（既定はdry-run）")
    parser.add_argument("--provider", choices=["claude", "codex", "antigravity"], default="claude")
    parser.add_argument("--settle-seconds", type=int, default=60,
                        help="Codex・Antigravity の実行後に利用率の反映を待つ秒数")
    parser.add_argument("--dry-run", action="store_true",
                        help="プラン表示のみ（既定。モデルを呼ばない）")
    parser.add_argument("--execute", action="store_true",
                        help="実際にモデルを実行して枠を消費する")
    parser.add_argument("--i-understand-this-burns-quota", action="store_true",
                        help="--execute と併せて必須の確認フラグ")
    parser.add_argument("--mock", action="store_true",
                        help="モデルを呼ばずに模擬データで記録・集計を検証する")
    parser.add_argument("--single-model", action="store_true",
                        help="サブエージェントと Advisor を禁止し、モデル ID を厳密に検査する")
    parser.add_argument("--config", action="append", metavar="[name=]model:effort",
                        help="構成（複数可）。既定はプロバイダー別")
    parser.add_argument("--tasks", help="課題名をカンマ区切りで指定（既定: 全部）")
    parser.add_argument("--blocks", type=int, default=1,
                        help="構成ごとのブロック繰り返し数（既定1）")
    parser.add_argument("--measure", choices=["block", "run"], default="block",
                        help="枠消費の測定単位（既定 block）")
    parser.add_argument("--shuffle", action="store_true",
                        help="ブロック内の構成順をシャッフルする")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", help="記録ファイルのベースパス（拡張子なし）")
    parser.add_argument("--claude-bin", default="claude",
                        help="claude実行ファイル（既定: claude）")
    parser.add_argument("--codex-image",
                        help="codex を隔離実行する Docker イメージ（コンテナ内では全操作を許可）")
    parser.add_argument("--agy-image",
                        help="agy を隔離実行する Docker イメージ（コンテナ内では全操作を許可）")
    parser.add_argument("--permission-mode", default="acceptEdits",
                        help="Claude Codeのpermission mode（既定 acceptEdits）")
    parser.add_argument("--max-turns", type=int, default=30)
    parser.add_argument("--task-timeout", type=int, default=1800,
                        help="1課題のタイムアウト秒（既定1800）")
    parser.add_argument("--usage-timeout", type=int, default=180,
                        help="as_of更新待ちの上限秒（既定180）")
    parser.add_argument("--manual-usage", action="store_true",
                        help="get_usageを使わず枠%を手入力する")
    parser.add_argument("--no-manual-fallback", action="store_true",
                        help="get_usage失敗時に手入力へ落とさずエラーにする")
    parser.add_argument("--idle-check-seconds", type=int, default=0,
                        help="開始前に背景消費をチェックする待機秒数（既定0=なし）")
    parser.add_argument("--double-quota", choices=["yes", "no"],
                        default="no", help="枠2倍期間として記録するか（既定no）")
    args = parser.parse_args(argv)

    if args.dry_run and (args.execute or args.mock):
        parser.error("--dry-run は実行モードと併用できません")
    if args.execute and args.mock:
        parser.error("--execute と --mock は併用できません")
    if args.execute and not args.i_understand_this_burns_quota:
        parser.error("実実行には --i-understand-this-burns-quota が必須です")
    if args.blocks < 1:
        parser.error("--blocks は1以上")

    if args.settle_seconds < 0 or args.usage_timeout <= 0:
        parser.error("反映待ちは0秒以上、取得タイムアウトは正の値を指定してください")
    if args.codex_image and args.provider != "codex":
        parser.error("--codex-image は Codex 専用です")
    if args.agy_image and args.provider != "antigravity":
        parser.error("--agy-image は Antigravity 専用です")
    if args.single_model and args.provider != "claude":
        parser.error("--single-model は Claude 専用です")
    configs = parse_configs(args.config or providers.DEFAULTS.get(args.provider))
    if args.provider == "antigravity":
        for config in configs:
            if not config["model"].startswith("gemini-") or not config["model"].endswith("-" + config["effort"]):
                parser.error("Gemini の effort 付きモデル ID と一致する effort を指定してください")
    if args.single_model and any(c["model"] in ("opus", "sonnet", "haiku") for c in configs):
        parser.error("--single-model では完全なモデル ID を指定してください")
    selected = [t.strip() for t in args.tasks.split(",")] if args.tasks else None
    tasks = discover_tasks(selected)
    plan = build_plan(args, configs, tasks)
    print_plan(args, plan)

    if args.mock or args.execute:
        execute(args, plan)
    else:
        print("\ndry-runのため、モデルは呼んでいません。実実行は "
              "--execute --i-understand-this-burns-quota を付けてください。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
