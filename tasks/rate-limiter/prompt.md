カレントディレクトリの `rate_limiter.py` にある `TokenBucket` クラスを仕様どおり実装してください。

- `TokenBucket(capacity, refill_per_second, now=0.0)`: 容量 `capacity`（正の数）、補充速度 `refill_per_second`（正の数）、初期時刻 `now`（秒、float）。開始時点ではバケットは満タンとする。`capacity` や `refill_per_second` が0以下なら `ValueError`。
- `allow(now, cost=1.0) -> bool`: 時刻 `now` までの経過時間に応じてトークンを補充（容量を超えない）してから、残量が `cost` 以上あれば `cost` を消費して `True`、足りなければ消費せず `False` を返す。`cost` が0以下なら `ValueError`。`cost` が容量を超える場合は常に `False`（例外にはしない）。
- 時刻が前回より巻き戻った場合（`now` が前回時刻より小さい）は、補充をせず、内部の基準時刻も更新しない（次の呼び出しで正しく経過が計算できること）。
- `available(now) -> float`: 時刻 `now` 時点で利用可能なトークン数を返す。ただしこの呼び出し自体は状態を変更しない（何度呼んでも同じ結果で、その後の `allow` の結果にも影響しない）。

作業はカレントディレクトリ内だけで行い、他のディレクトリのファイルは読まないでください。実装後に自分で簡単な動作確認をしてから終了してください。
