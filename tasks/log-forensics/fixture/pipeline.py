"""イベント集計パイプライン本体。

ログファイル（運用ログとイベント行が混ざったもの）を読み、
業務日付 × イベント種別ごとに件数と金額を集計する。

使い方:
    python3 pipeline.py logs/app.log            # 表形式で表示
    python3 pipeline.py logs/app.log --json     # JSON で表示
    python3 pipeline.py logs/app.log --stats    # 処理統計も表示

公開 API（他のツールから import される）:
    aggregate_lines(lines) -> {"YYYY-MM-DD|<type>": {"count": n, "amount": yen}}
    aggregate_log(path)    -> 同上（ファイルを読み込む版）

集計の流れは、行のパース（events）→ 重複排除 → 遅延イベントの
切り捨て判定 → バケットへの加算、という順。もともとストリーミング
集計として書かれたものを日次バッチに転用しているため、到着順に
依存する判定が残っている。
"""

import argparse
import sys
from datetime import timedelta

import config
import report
from events import bucket_key, parse_line


class Aggregator:
    """イベントを 1 件ずつ受け取って集計していくクラス。

    状態として、見たことのある重複判定キー、到着したイベントの
    最大発生時刻（watermark の基準）、バケットごとの集計値、
    処理統計を持つ。
    """

    def __init__(self, allowed_lateness_seconds=None):
        if allowed_lateness_seconds is None:
            allowed_lateness_seconds = config.ALLOWED_LATENESS_SECONDS
        self.allowed_lateness = timedelta(seconds=allowed_lateness_seconds)
        self._seen_keys = set()
        self._max_corrected_ts = None
        self._result = {}
        self.stats = {
            "lines": 0,
            "events": 0,
            "noise": 0,
            "duplicates": 0,
            "dropped_late": 0,
            "counted": 0,
        }

    # -- 内部判定 ----------------------------------------------------

    def _dedup_key(self, event):
        """重複判定に使うキー。

        同じユーザーが同じ日に同じ種別の行動を繰り返しても、
        日次レポートでは 1 件として数えるためのキー。
        """
        return (event.user_id, event.event_type, bucket_key(event).split("|")[0])

    def _is_too_late(self, event):
        """watermark より古いイベントかどうか。

        これまでに見た最大の発生時刻から許容遅延を引いた時刻より
        前のイベントは、確定済みの集計に入れ直せないため遅延と
        みなす。
        """
        if self._max_corrected_ts is None:
            return False
        watermark = self._max_corrected_ts - self.allowed_lateness
        return event.corrected_ts < watermark

    def _advance_watermark(self, event):
        if (
            self._max_corrected_ts is None
            or event.corrected_ts > self._max_corrected_ts
        ):
            self._max_corrected_ts = event.corrected_ts

    # -- 投入 --------------------------------------------------------

    def add_event(self, event):
        """イベント 1 件を集計に反映する。数えたら True。"""
        self.stats["events"] += 1
        self._advance_watermark(event)

        key = self._dedup_key(event)
        if key in self._seen_keys:
            self.stats["duplicates"] += 1
            return False
        self._seen_keys.add(key)

        if self._is_too_late(event):
            self.stats["dropped_late"] += 1
            return False

        bucket = self._result.setdefault(
            bucket_key(event), {"count": 0, "amount": 0}
        )
        bucket["count"] += 1
        bucket["amount"] += event.amount_yen
        self.stats["counted"] += 1
        return True

    def add_line(self, line):
        """ログ 1 行を処理する。イベントとして数えたら True。"""
        self.stats["lines"] += 1
        event = parse_line(line)
        if event is None:
            self.stats["noise"] += 1
            return False
        return self.add_event(event)

    def add_lines(self, lines):
        """複数行を順に処理する。"""
        for line in lines:
            self.add_line(line)
        return self

    # -- 結果 --------------------------------------------------------

    def result(self):
        """集計結果を日付・種別順に並んだ辞書で返す。"""
        return {key: dict(row) for key, row in report.sorted_items(self._result)}


def aggregate_lines(lines):
    """ログ行の iterable を集計して結果辞書を返す。"""
    aggregator = Aggregator()
    aggregator.add_lines(lines)
    return aggregator.result()


def aggregate_log(path):
    """ログファイルを集計して結果辞書を返す。"""
    with open(path, encoding="utf-8") as handle:
        return aggregate_lines(handle)


def aggregate_log_with_stats(path):
    """ログファイルを集計し、(結果辞書, 処理統計) を返す。"""
    aggregator = Aggregator()
    with open(path, encoding="utf-8") as handle:
        aggregator.add_lines(handle)
    return aggregator.result(), dict(aggregator.stats)


def main(argv=None):
    parser = argparse.ArgumentParser(description="イベントログの日次集計")
    parser.add_argument("path", nargs="?", default="logs/app.log",
                        help="集計対象のログファイル")
    parser.add_argument("--json", action="store_true",
                        help="表形式ではなく JSON で出力する")
    parser.add_argument("--stats", action="store_true",
                        help="処理統計を標準エラーに出力する")
    args = parser.parse_args(argv)

    result, stats = aggregate_log_with_stats(args.path)
    if args.json:
        print(report.format_json(result))
    else:
        print(report.format_table(result))
    if args.stats:
        print(report.format_stats(stats), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
