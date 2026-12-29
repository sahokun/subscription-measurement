#!/usr/bin/env python3
"""Offline self-test: parsers + aggregation math. Never invokes claude."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aggregate
import providers
import runner


def check(name, condition):
    print(f"{'OK ' if condition else 'NG '} {name}")
    if not condition:
        raise SystemExit(f"selftest failed: {name}")


def main():
    # --- get_usage response parsing (shape variants) ---
    payload = {"type": "control_response", "response": {
        "request_id": "x", "subtype": "success",
        "response": {"subscription_type": "pro", "as_of": "2026-12-27T12:00:00Z",
                     "rate_limits": {
                         "seven_day": {"utilization": 42,
                                       "utilization_precise": 42.3},
                         "five_hour": {"utilization_precise": 10.5}}}}}
    reading = runner.parse_usage_response(payload)
    check("seven_day precise", reading["seven_day"] == 42.3)
    check("five_hour precise", reading["five_hour"] == 10.5)
    check("as_of", reading["as_of"] == "2026-12-27T12:00:00Z")

    # --- stream-json result parsing ---
    stream = "\n".join([
        json.dumps({"type": "system", "subtype": "init"}),
        json.dumps({"type": "result", "total_cost_usd": 0.5,
                    "duration_ms": 60000, "num_turns": 8, "is_error": False,
                    "usage": {"input_tokens": 100, "output_tokens": 200,
                              "cache_creation_input_tokens": 300,
                              "cache_read_input_tokens": 400,
                              "cache_creation": {
                                  "ephemeral_1h_input_tokens": 250,
                                  "ephemeral_5m_input_tokens": 50}},
                    "modelUsage": {"claude-opus-5-6": {"costUSD": 0.5}}}),
    ])
    parsed = runner.parse_stream_result(stream)
    check("total_cost_usd", parsed["total_cost_usd"] == 0.5)
    check("cache tokens", parsed["cache_read_input_tokens"] == 400)
    check("ephemeral 1h", parsed["ephemeral_1h_input_tokens"] == 250)

    # --- aggregation: block mode, double-quota correction ---
    records = []
    for config, model, effort, block_delta, successes in [
            ("opus-medium", "claude-opus-5-6", "medium", 0.7, 3),
            ("opus-high", "claude-opus-5-6", "high", 1.0, 4),
            ("sonnet-high", "claude-sonnet-5-6", "high", 0.9, 4)]:
        records.append({
            "record_type": "block", "config": config, "model": model,
            "effort": effort, "n_tasks": 4, "mock": True,
            "double_quota": True, "seven_day_delta": block_delta})
        for i in range(4):
            records.append({
                "record_type": "task", "config": config, "model": model,
                "effort": effort, "task": f"t{i}", "mock": True,
                "double_quota": True, "success": i < successes,
                "input_tokens": 1000, "output_tokens": 2000,
                "cache_creation_input_tokens": 3000,
                "cache_read_input_tokens": 4000,
                "total_cost_usd": 0.5, "duration_s": 60.0})
    results = {r["config"]: r for r in aggregate.summarize(records)}
    # opus-medium: corrected delta/task = 0.7*2/4 = 0.35%
    check("delta/task double-corrected",
          abs(results["opus-medium"]["delta_per_task"] - 0.35) < 1e-9)
    # effective = 20 * 0.35 / (100*4.345)
    expected = 20 * 0.35 / 434.5
    check("effective $/task",
          abs(results["opus-medium"]["effective_usd_per_task"] - expected) < 1e-9)
    check("effective $/success (3/4)",
          abs(results["opus-medium"]["effective_usd_per_success"]
              - expected / 0.75) < 1e-9)
    check("success rate", results["opus-high"]["success_rate"] == 1.0)
    # ratio opus-medium/opus-high = 0.35/0.5 = 0.7
    ratio = (results["opus-medium"]["delta_per_task"]
             / results["opus-high"]["delta_per_task"])
    check("ratio vs baseline", abs(ratio - 0.7) < 1e-9)
    # worst-case rounding error: 0.1% x1 reading pair x2 (double) /4 tasks
    check("rounding error",
          abs(results["opus-medium"]["delta_per_task_err_worst"] - 0.05) < 1e-9)

    check("quota reset", runner.delta(1, 99) is None)
    check("reset across increasing readings", runner.weekly_delta(
        {"reset": "b", "seven_day": 2}, {"reset": "a", "seven_day": 1}) is None)
    manual = [{"record_type": "task", "config": "a", "task": "t",
               "seven_day_delta": 2, "usage_source": "manual", "success": True}]
    summary = aggregate.summarize(manual)[0]
    check("manual resolution", summary["delta_per_task_err_worst"] == 1)
    check("missing cost", summary["api_cost_per_task"] is None)
    from unittest.mock import patch
    with patch.object(runner, "read_usage", return_value={"as_of": "2"}):
        try:
            runner.read_usage_fresh("claude", "1", timeout=0)
        except RuntimeError:
            pass
        else:
            raise AssertionError("mid-task sample accepted")

    clean = dict(manual[0], single_model=True, model_valid=True,
                 model="claude-sonnet-5-6", block_id="clean",
                 model_usage={"claude-sonnet-5-6": {}})
    mixed = dict(clean, block_id="mixed",
                 model_usage={"claude-sonnet-5-6": {}, "claude-opus-5-6": {}})
    check("exclude entire mixed block", aggregate.summarize(
        [clean, mixed, dict(clean, block_id="mixed")])[0]["tasks"] == 1)
    check("missing model usage", not runner.matches_model(dict(clean, model_usage={})))
    check("wrong model", not runner.matches_model(dict(clean, model="claude-opus-5-6")))
    try:
        aggregate.summarize([clean, manual[0]])
    except ValueError:
        pass
    else:
        raise AssertionError("measurement modes combined")

    codex = providers.parse_result("codex", json.dumps({
        "type": "turn.completed",
        "usage": {"input_tokens": 120, "cached_input_tokens": 90, "output_tokens": 18}
    }))
    check("Codex uncached input", codex["input_tokens"] == 30)
    check("Codex incomplete turn", "error" in providers.parse_result("codex", ""))
    gemini = providers.parse_result("antigravity", json.dumps({
        "status": "SUCCESS", "usage": {"output_tokens": 12, "cache_read_tokens": 42}
    }))
    check("Antigravity cache", gemini["cache_read_input_tokens"] == 42)
    check("Antigravity failure", "error" in providers.parse_result(
        "antigravity", '{"status":"ERROR"}'))
    check("Codex on host", providers.codex_command(None) == ["codex"])
    check("Antigravity on host", providers.agy_command(None) == ["agy"])
    import tempfile
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(providers.shutil, "which", return_value="/usr/bin/true"):
        cmd = providers.agy_command("img", tmp + "/copy", "n")
        codex_cmd = providers.codex_command("img", tmp + "/copy", "n")
    targets = [cmd[i + 1].split(":", 1)[1] for i, part in enumerate(cmd) if part == "-v"]
    check("Antigravity container mounts", targets == [
        "/usr/local/bin/agy:ro", "/auth:ro", "/work", "/transcript"])
    codex_targets = [codex_cmd[i + 1].split(":", 1)[1]
                     for i, part in enumerate(codex_cmd) if part == "-v"]
    check("Codex container mounts", codex_targets == [
        "/opt/codex-bin:ro", "/auth/auth.json:ro", "/work"])
    stale = {"seven_day": 2.1, "five_hour": 8.6, "reset": "a", "short_reset": "a"}
    fresh = {"seven_day": 2.9, "five_hour": 0.1, "reset": "a", "short_reset": "b"}
    check("Antigravity latest reading", providers.latest_reading([fresh, stale]) == fresh)
    integer = dict(manual[0], provider="codex", usage_source="codex", seven_day_delta=0)
    check("Codex integer resolution", aggregate.summarize([integer])[0]["delta_per_task_err_worst"] == 1)
    try:
        aggregate.summarize([integer, manual[0]])
    except ValueError:
        pass
    else:
        raise AssertionError("different providers combined")

    # --- task discovery ---
    tasks = runner.discover_tasks()
    check("7 tasks discovered", len(tasks) == 7)
    check("heavy tasks discovered",
          {"billing-bugfix", "spec-feature", "log-forensics"}
          <= {t["name"] for t in tasks})
    configs = runner.parse_configs(None)
    check("default configs", [c["name"] for c in configs]
          == ["opus-medium", "opus-high", "sonnet-high"])
    check("custom config",
          runner.parse_configs(["x=claude-opus-5-6:low"])[0]["effort"] == "low")

    print("\nselftest: all OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
