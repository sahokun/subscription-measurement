"""ログ行のパースとイベント時刻の解釈。

ログファイルには 2 種類の行が混ざっている。

- イベント行: JSON 形式。kind が "event" で、event_id / user_id /
  event_type / amount_yen / host / ts / received_at / attempt を持つ。
  ts はイベントを記録したホストの時計による発生時刻、
  received_at は取り込みサーバ（正確な時計）での受信時刻。
  どちらも ISO 8601 の UTC 表記（末尾 Z）。
- それ以外の行: INFO / WARN などの運用ログ。集計対象ではない。

このモジュールは 1 行を Event に変換することと、Event から
業務日付（集計のバケット）を求めることだけを担当する。
重複排除や集計そのものは pipeline 側の責務。
"""

import json
from dataclasses import dataclass
from datetime import datetime, timezone

import config


@dataclass(frozen=True)
class Event:
    """パース済みのイベント 1 件。"""

    event_id: str
    user_id: str
    event_type: str
    amount_yen: int
    host: str
    ts: datetime
    received_at: datetime
    attempt: int = 1

    @property
    def corrected_ts(self):
        """ホストの時計補正を適用した発生時刻。"""
        return self.ts + config.clock_correction(self.host)

    @property
    def ingest_delay_seconds(self):
        """受信時刻と記録上の発生時刻の差（秒）。"""
        return (self.received_at - self.ts).total_seconds()

    @property
    def is_retry(self):
        """再送（リトライ）で届いた行かどうか。"""
        return self.attempt > 1


def parse_timestamp(text):
    """ISO 8601 文字列（末尾 Z 可）を aware な datetime にする。"""
    if not isinstance(text, str) or not text:
        raise ValueError(f"timestamp must be a non-empty string: {text!r}")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    moment = datetime.fromisoformat(normalized)
    if moment.tzinfo is None:
        # オフセットなしは UTC として記録されたものとみなす。
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def format_timestamp(moment):
    """datetime を末尾 Z の ISO 8601 文字列に戻す（表示用）。"""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_fields(obj):
    missing = [name for name in config.REQUIRED_FIELDS if name not in obj]
    if missing:
        raise ValueError(f"event line is missing fields: {missing}")
    if obj["event_type"] not in config.EVENT_TYPES:
        raise ValueError(f"unknown event_type: {obj['event_type']!r}")
    amount = obj["amount_yen"]
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValueError(f"amount_yen must be an int: {amount!r}")
    if amount < 0:
        raise ValueError(f"amount_yen must not be negative: {amount!r}")
    for name in ("event_id", "user_id", "host"):
        if not isinstance(obj[name], str) or not obj[name]:
            raise ValueError(f"{name} must be a non-empty string")


def parse_line(line):
    """ログ 1 行を Event に変換する。イベント行でなければ None。

    JSON として読めない行や、kind が event でない行は運用ログと
    みなして None を返す。イベント行の形をしていて必須フィールドが
    欠けているものは ValueError。
    """
    text = line.strip()
    if not text or not text.startswith("{"):
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    if obj.get("kind") != config.EVENT_LINE_KIND:
        return None
    _validate_fields(obj)
    attempt = obj.get("attempt", 1)
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError(f"attempt must be a positive int: {attempt!r}")
    return Event(
        event_id=obj["event_id"],
        user_id=obj["user_id"],
        event_type=obj["event_type"],
        amount_yen=obj["amount_yen"],
        host=obj["host"],
        ts=parse_timestamp(obj["ts"]),
        received_at=parse_timestamp(obj["received_at"]),
        attempt=attempt,
    )


def business_date(event):
    """イベントが属する業務日付（集計バケットの日）を返す。

    ホストの時計補正を適用した発生時刻を、業務タイムゾーンの
    日付に落とす。全ホストで同じ物差しを使うため、まず UTC に
    正規化してから日付を取る。
    """
    corrected = event.corrected_ts.astimezone(timezone.utc)
    return corrected.date()


def bucket_key(event):
    """集計結果のキー文字列 ``YYYY-MM-DD|<event_type>`` を返す。"""
    return f"{business_date(event).isoformat()}|{event.event_type}"


def describe_event(event):
    """デバッグ表示用の 1 行要約。"""
    return (
        f"{event.event_id} user={event.user_id} type={event.event_type} "
        f"host={event.host} ts={format_timestamp(event.ts)} "
        f"received_at={format_timestamp(event.received_at)} "
        f"attempt={event.attempt} bucket={bucket_key(event)}"
    )
