#!/usr/bin/env python3
"""Aggregate subscription quota measurement records.

Reads runner JSONL records and reports, per configuration:
  - seven_day delta % per task (corrected x2 for double-quota period)
  - subscription effective $/task and $/success
  - tokens / time / API list cost per task
  - ratios against a baseline configuration
  - rounding error from the 0.1% reading resolution

Effective cost formula (Claude Pro, monthly fee F):
  effective $/task = F * delta_percent_per_task / (100 * weeks_per_month)
"""

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

from runner import matches_model


def load_records(paths, include_mock):
    records = []
    for path in paths:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if row.get("mock") and not include_mock:
                continue
            records.append(row)
    return records


def corrected_delta(row):
    """Delta % normalized to the normal (non-double) quota period."""
    value = row.get("seven_day_delta")
    if value is None or not 0 <= value <= 100:
        return None
    return value * 2.0 if row.get("double_quota") else value


def summarize(records, monthly_fee=20.0, weeks_per_month=4.345):
    providers = {r.get("provider", "claude") for r in records}
    if len(providers) > 1:
        raise ValueError("異なるプロバイダーの記録は別々に集計してください")
    modes = {bool(r.get("single_model")) for r in records}
    if len(modes) > 1:
        raise ValueError("単一モデル測定と通常測定は別々に集計してください")
    if modes == {True}:
        invalid = {r["block_id"] for r in records
                   if r.get("model_valid") is not True
                   or (r["record_type"] == "task" and not matches_model(r))}
        for block_id in sorted(invalid):
            print(f"モデル検査に失敗したブロックを除外: {block_id}", file=sys.stderr)
        configs_before = {r["config"] for r in records}
        records = [r for r in records if r["block_id"] not in invalid]
        if not records:
            raise ValueError("単一モデル検査を通過したブロックがありません")
        if {r["config"] for r in records} != configs_before:
            raise ValueError("モデル検査の結果、有効なブロックがない構成があります")
    tasks = [r for r in records if r.get("record_type") == "task"]
    blocks = [r for r in records if r.get("record_type") == "block"]
    if len({bool(r.get("mock")) for r in records}) > 1:
        raise ValueError("模擬データと実測データは別々に集計してください")
    configs = {}
    names = []
    for row in tasks + blocks:
        if row["config"] not in configs:
            configs[row["config"]] = {
                "config": row["config"], "model": row.get("model"),
                "effort": row.get("effort"), "tasks": 0, "successes": 0,
                "delta_total": 0.0, "delta_readings": 0, "delta_tasks": 0,
                "input_tokens": 0, "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "total_cost_usd": 0.0, "duration_s": 0.0,
                "double_quota_any": False,
            }
            names.append(row["config"])
        entry = configs[row["config"]]
        if (row.get("model"), row.get("effort")) != (entry["model"], entry["effort"]):
            raise ValueError("同名の構成に異なるモデルまたは effort が含まれています")
        if row.get("double_quota"):
            configs[row["config"]]["double_quota_any"] = True

    for row in tasks:
        entry = configs[row["config"]]
        entry["tasks"] += 1
        entry["successes"] += 1 if row.get("success") else 0
        for key in ("input_tokens", "output_tokens",
                    "cache_creation_input_tokens", "cache_read_input_tokens",
                    "total_cost_usd", "duration_s"):
            if isinstance(row.get(key), (int, float)):
                if entry[key] is not None:
                    entry[key] += row[key]
            else:
                entry[key] = None
        # run-mode records carry their own delta
        value = corrected_delta(row)
        if value is not None:
            entry["delta_total"] += value
            entry["delta_readings"] += 1
            entry["delta_tasks"] += 1

    for row in blocks:
        entry = configs[row["config"]]
        value = corrected_delta(row)
        if value is not None:
            entry["delta_total"] += value
            entry["delta_readings"] += 1
            entry["delta_tasks"] += row.get("n_tasks") or 0

    results = []
    for name in names:
        e = configs[name]
        n = e["tasks"]
        if not n or e["delta_tasks"] != n:
            raise ValueError(f"{name}: 利用率が欠落、リセット、または課題数と不一致です")
        workload = Counter(r["task"] for r in tasks if r["config"] == name)
        if name == names[0]:
            reference = workload
        elif workload != reference:
            raise ValueError("構成ごとの課題と反復数を揃えてください")
        delta_per_task = e["delta_total"] / n
        err_total_worst = sum(
            (1.0 if row.get("usage_source") in ("manual", "manual-fallback", "coarse", "codex") else 0.1)
            * (2 if row.get("double_quota") else 1)
            for row in tasks + blocks
            if row["config"] == name and corrected_delta(row) is not None
        )
        err_per_task = None if "antigravity" in providers else err_total_worst / n
        effective = (monthly_fee * delta_per_task / (100 * weeks_per_month)
                     if delta_per_task is not None else None)
        effective_err = (monthly_fee * err_per_task / (100 * weeks_per_month)
                         if err_per_task is not None else None)
        success_rate = e["successes"] / n if n else None
        results.append({
            **e, "provider": next(iter(providers)),
            "success_rate": success_rate,
            "delta_per_task": delta_per_task,
            "delta_per_task_err_worst": err_per_task,
            "delta_rel_err": (err_per_task / delta_per_task
                              if delta_per_task and err_per_task is not None else None),
            "effective_usd_per_task": effective,
            "effective_usd_per_task_err": effective_err,
            "effective_usd_per_success": (
                effective / success_rate
                if effective is not None and success_rate else None),
            "tokens_per_task": {
                key: (e[key] / n if e[key] is not None else None)
                for key in ("input_tokens", "output_tokens",
                            "cache_creation_input_tokens",
                            "cache_read_input_tokens")},
            "api_cost_per_task": e["total_cost_usd"] / n if e["total_cost_usd"] is not None else None,
            "seconds_per_task": e["duration_s"] / n if e["duration_s"] is not None else None,
        })
    return results


def fmt(value, digits=4, suffix=""):
    if value is None:
        return "-"
    return f"{value:.{digits}f}{suffix}"


def print_report(results, baseline):
    if not results:
        print("集計対象の記録がありません（mock記録は --include-mock が必要です）")
        return
    print("| 構成 | 課題数 | 成功率 | Δ%/task（通常換算） | 実効$/task | "
          "実効$/成功 | API$/task | 秒/task |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    for r in results:
        delta_error = r["delta_per_task_err_worst"]
        cost_error = r["effective_usd_per_task_err"]
        delta_suffix = f" ±{delta_error:.3f}" if delta_error is not None else ""
        cost_suffix = f" ±{cost_error:.4f}" if cost_error is not None else ""
        print(f"| {r['config']} ({r['model']}/{r['effort']}) | {r['tasks']} | "
              f"{fmt(r['success_rate'] * 100 if r['success_rate'] is not None else None, 0, '%')} | "
              f"{fmt(r['delta_per_task'], 3)}{delta_suffix} | "
              f"{fmt(r['effective_usd_per_task'])}{cost_suffix} | "
              f"{fmt(r['effective_usd_per_success'])} | "
              f"{fmt(r['api_cost_per_task'], 3)} | "
              f"{fmt(r['seconds_per_task'], 0)} |")
    print()
    for r in results:
        tokens = r["tokens_per_task"]
        print(f"- {r['config']}: tokens/task in={fmt(tokens['input_tokens'], 0)} "
              f"out={fmt(tokens['output_tokens'], 0)} "
              f"cache_write={fmt(tokens['cache_creation_input_tokens'], 0)} "
              f"cache_read={fmt(tokens['cache_read_input_tokens'], 0)}"
              + ("（2倍期間の記録を含むためΔは2倍補正済み）"
                 if r["double_quota_any"] else ""))
        if r["provider"] == "claude" and r["delta_total"] < 0.5:
            print(f"  警告: {r['config']} の総Δが0.5%未満です。"
                  "読み取り誤差が相対的に大きいので、ブロックを増やしてください。")
    base = next((r for r in results if r["config"] == baseline), None)
    if base and base["delta_per_task"]:
        print(f"\n基準 {baseline} との比（Δ%/task、1未満が節約）:")
        for r in results:
            if r["delta_per_task"] is None:
                continue
            ratio = r["delta_per_task"] / base["delta_per_task"]
            print(f"- {r['config']}: {ratio:.3f}倍"
                  f"（節約率 {(1 - ratio) * 100:.1f}%）")
    # Pairwise note for the headline comparison when both are present.
    by_name = {r["config"]: r for r in results}
    if "opus-medium" in by_name and "sonnet-high" in by_name:
        a, b = by_name["opus-medium"], by_name["sonnet-high"]
        if a["delta_per_task"] and b["delta_per_task"]:
            print(f"\nopus-medium vs sonnet-high: Δ比 "
                  f"{a['delta_per_task'] / b['delta_per_task']:.3f}倍、"
                  f"成功率 {fmt(a['success_rate'] * 100, 0, '%')} vs "
                  f"{fmt(b['success_rate'] * 100, 0, '%')}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="枠消費測定の集計")
    parser.add_argument("files", nargs="+", help="runnerのJSONL記録")
    parser.add_argument("--include-mock", action="store_true",
                        help="mock記録も集計に含める")
    parser.add_argument("--monthly-fee", type=float, default=20.0,
                        help="月額USD（既定20 = Claude Pro）")
    parser.add_argument("--weeks-per-month", type=float, default=4.345)
    parser.add_argument("--baseline", default="opus-high",
                        help="比の基準構成（既定 opus-high）")
    parser.add_argument("--json", action="store_true", help="JSONでも出力する")
    args = parser.parse_args(argv)

    if not math.isfinite(args.monthly_fee) or args.monthly_fee < 0 or not math.isfinite(args.weeks_per_month) or args.weeks_per_month <= 0:
        parser.error("月額は0以上、月あたりの週数は正の有限値を指定してください")
    records = load_records(args.files, args.include_mock)
    try:
        results = summarize(records, args.monthly_fee, args.weeks_per_month)
    except ValueError as exc:
        parser.error(str(exc))
    print_report(results, args.baseline)
    if args.json:
        print("\n```json")
        print(json.dumps(results, ensure_ascii=False, indent=2))
        print("```")
    return 0


if __name__ == "__main__":
    sys.exit(main())
