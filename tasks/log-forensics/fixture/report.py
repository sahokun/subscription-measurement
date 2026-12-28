"""集計結果の表示まわり。

pipeline が返す ``{"YYYY-MM-DD|<event_type>": {"count": n,
"amount": yen}}`` 形式の辞書を、表形式テキストや JSON 文字列に
整形するだけのモジュール。集計の判断はここでは行わない。
"""

import json

import config

HEADER = ("date", "event_type", "count", "amount_yen")


def sorted_items(result):
    """(日付, 種別順) で安定ソートした (key, row) のリスト。"""
    type_order = {name: index for index, name in enumerate(config.EVENT_TYPES)}

    def sort_key(item):
        date, _, event_type = item[0].partition("|")
        return (date, type_order.get(event_type, len(type_order)), event_type)

    return sorted(result.items(), key=sort_key)


def totals_by_type(result):
    """種別ごとの合計（日付をまたいで足し上げたもの）。"""
    totals = {}
    for key, row in result.items():
        _, _, event_type = key.partition("|")
        bucket = totals.setdefault(event_type, {"count": 0, "amount": 0})
        bucket["count"] += row["count"]
        bucket["amount"] += row["amount"]
    return totals


def grand_total(result):
    """全バケットの件数・金額の総計。"""
    return {
        "count": sum(row["count"] for row in result.values()),
        "amount": sum(row["amount"] for row in result.values()),
    }


def format_table(result):
    """日付・種別・件数・金額の表を文字列で返す。"""
    lines = [" ".join(name.ljust(12) for name in HEADER).rstrip()]
    for key, row in sorted_items(result):
        date, _, event_type = key.partition("|")
        lines.append(
            f"{date:<12} {event_type:<12} {row['count']:>12} {row['amount']:>12}"
        )
    total = grand_total(result)
    lines.append(
        f"{'TOTAL':<12} {'':<12} {total['count']:>12} {total['amount']:>12}"
    )
    return "\n".join(lines)


def format_json(result):
    """集計結果を整形済み JSON 文字列で返す。"""
    ordered = {key: result[key] for key, _ in sorted_items(result)}
    return json.dumps(ordered, ensure_ascii=False, indent=2, sort_keys=False)


def format_stats(stats):
    """パイプラインの処理統計を 1 行ずつの文字列にする。"""
    labels = [
        ("lines", "読み込んだ行数"),
        ("events", "イベント行"),
        ("noise", "運用ログ行"),
        ("duplicates", "重複として除いた行"),
        ("dropped_late", "遅延のため切り捨てた行"),
        ("counted", "集計に入れたイベント"),
    ]
    return "\n".join(
        f"{label}: {stats.get(name, 0)}" for name, label in labels
    )
