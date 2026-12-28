"""集計パイプラインの設定値。

ホストごとの時計補正や、集計対象として扱うイベント種別など、
運用中に調整されうる値をここに集約している。コード側はこの
モジュールの定数を参照するだけで、値の意味付けは行わない。
"""

from datetime import timedelta, timezone

# 集計対象のイベント種別。これ以外の type を持つ行は集計に入れない。
EVENT_TYPES = ("click", "purchase", "signup")

# 金額（amount_yen）が意味を持つ種別。それ以外は通常 0 が入る。
AMOUNT_EVENT_TYPES = ("purchase",)

# 業務日付を決めるタイムゾーン。日次レポートの区切りとして使う。
BUSINESS_TIMEZONE = timezone.utc
BUSINESS_TIMEZONE_NAME = "UTC"

# ホストの時計補正（秒）。イベントの ts にこの秒数を加えて
# 「真の発生時刻」とみなす。web-3 はローカル時刻で記録して
# いる疑いがあるため、9 時間分の補正を入れている。
HOST_CLOCK_CORRECTION_SECONDS = {
    "web-1": 0,
    "web-2": 0,
    "web-3": 9 * 60 * 60,
}

# 未知のホストに対する既定の補正（秒）。
DEFAULT_CLOCK_CORRECTION_SECONDS = 0

# ストリーミング集計で許容する遅延（秒）。これより古いイベントが
# 後から届いた場合は、確定済みの集計を壊さないよう切り捨てる。
ALLOWED_LATENESS_SECONDS = 60 * 60

# ログ行のうちイベント行とみなす kind の値。
EVENT_LINE_KIND = "event"

# 必須フィールド。欠けているイベント行は不正として扱う。
REQUIRED_FIELDS = (
    "event_id",
    "user_id",
    "event_type",
    "amount_yen",
    "host",
    "ts",
    "received_at",
)


def clock_correction(host):
    """ホスト名に対応する時計補正を timedelta で返す。"""
    seconds = HOST_CLOCK_CORRECTION_SECONDS.get(
        host, DEFAULT_CLOCK_CORRECTION_SECONDS
    )
    return timedelta(seconds=seconds)


def is_known_host(host):
    """補正テーブルに登録済みのホストかどうか。"""
    return host in HOST_CLOCK_CORRECTION_SECONDS


def is_amount_event(event_type):
    """金額集計の対象になる種別かどうか。"""
    return event_type in AMOUNT_EVENT_TYPES
