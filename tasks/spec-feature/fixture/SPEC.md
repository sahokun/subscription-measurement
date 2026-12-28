# taskflow 機能追加仕様書

## 1. 概要

`taskflow` は小さなタスクスケジューラである。既存実装（タスクの登録・完了・
取消・検索・期限まわりの問い合わせ・v1形式の保存）は動作しており、これを
壊さずに次の4機能を追加する。

1. 繰り返し（recurrence）の展開と、繰り返しタスクの一括生成
2. タスク間の依存関係（循環検出つき）と、実行可能タスクの判定
3. 優先度のエイジング（待たされたタスクを少しずつ繰り上げる）
4. 保存形式 v2 への移行（v1 の読み込み互換を維持）と、冪等なインポート

ファイル構成は次のとおり。新しいモジュールを追加してもよいが、公開APIの
名前・シグネチャは本書のとおりにすること。標準ライブラリのみを使うこと。

| ファイル | 役割 |
|---|---|
| `taskflow/models.py` | `Task` データクラスと入力検証 |
| `taskflow/dates.py` | 日付ユーティリティ |
| `taskflow/scheduler.py` | `Scheduler` 本体。依存・エイジング等の入口はスタブ |
| `taskflow/recurrence.py` | 繰り返し展開。スタブ |
| `taskflow/storage.py` | JSON入出力と v1→v2 移行。移行はスタブ |
| `taskflow/importer.py` | 冪等インポート。スタブ |
| `data/sample_v1.json` | v1形式のサンプル（任意項目を欠くタスクを含む） |

公開APIは `taskflow/__init__.py` から再公開されている名前である。
`expand_recurrence`、`next_occurrence`、`migrate_v1_to_v2`、`import_tasks`、
および `Scheduler` のスタブメソッドを実装し、`Scheduler.to_dict` /
`Scheduler.from_dict` を第5節のとおり拡張すること。

## 2. 既存の振る舞い（回帰させないこと）

- 日付は `datetime.date` か厳密な `YYYY-MM-DD` 文字列で受け取る。
  `datetime.datetime` は日付として受け付けず `ValueError`。存在しない日付
  （2026-02-30）や `2026/01/01` 形式も `ValueError`。
- `Task.id` と `title` は前後の空白を除いた非空文字列。`priority` は
  1〜5 の整数（5が最優先）で、`True` のような bool は整数として認めない。
  `status` は `pending` / `completed` / `cancelled` のいずれか。
- `tags` は空白除去・小文字化・重複除去（初出順を保持）したタプルになる。
  文字列そのものを `tags` に渡すのは誤りで `ValueError`。
- `Scheduler` は挿入順を保持する。挿入時に振る `seq` は1から単調増加し、
  削除しても再利用しない。同じ id の追加は `ValueError`、存在しない id の
  取得は `KeyError`（`find_task` だけは `None` を返す）。
- 完了・取消は冪等（完了済みを再度完了してもよい）が、取消済みの完了と
  完了済みの取消は `ValueError`。`reopen_task` はどの状態からでも
  `pending` に戻す。完了操作は依存関係を見ない（ブロック中でも完了できる）。
- `postpone` / `postpone_months` は期限のある `pending` タスクだけに使える。
  月単位の移動は月末にクランプする（1月31日 + 1か月 = 2月28日）。
- `due_between(start, end)` は両端を含む。取消済みは決して含めず、完了済みは
  `include_completed=True` のときだけ含める。並びは期限日、次に `seq`。
  `start > end` は `ValueError`。
- `search` はタイトルの部分一致（大文字小文字を区別しない）か、タグの完全一致。
- `stats` は状態別・優先度別の件数と完了率を返す。空でも例外にしない。
- `delete_task` はそのタスクへの／からの依存辺も一緒に取り除く。
- `clone` はタスクと依存関係を複製し、順序と `seq` を保つ。複製側の変更が
  元に影響してはならない。
- v1文書の読み込みでは任意項目の欠落を補う。`priority` は3、`tags` は空、
  `status` は `pending`、`due_date` は `None`、`created_on` は欠けていれば
  `due_date`、それもなければ `1970-01-01`（「今日」に依存させない）。

## 3. 繰り返しの展開

```python
expand_recurrence(rule, start, window_start, window_end, exceptions=()) -> list[date]
next_occurrence(rule, start, after, exceptions=()) -> date | None
```

`rule` は辞書で、使えるキーは `freq`（必須）、`interval`、`count`、`until`、
`by_weekday`、`by_month_day` のみ。未知のキーは `ValueError`。
`count` / `until` / `by_weekday` / `by_month_day` は値が `None` なら
「指定なし」として扱う。`start`、`window_start`、`window_end`、`after`、
`until`、例外日は日付か ISO 文字列で受け取る（第2節の日付規則に従う）。

### 3.1 共通規則

- `freq` は `"daily"` / `"weekly"` / `"monthly"` のいずれか。それ以外は
  `ValueError`。
- `interval` は既定1、1以上の整数。0以下・bool・非整数は `ValueError`。
- `count` は1以上の整数。`until` は `start` より前なら `ValueError`。
  `count` と `until` の両方を指定したら、早く尽きる方で止まる。
  `until` 当日の発生は含む。
- 発生は `start` 以降だけを数える。`count` は、例外日による除去や
  ウィンドウによる絞り込みの**前**に生成された発生の総数である。
  つまり例外日で1件消えても、その分だけ先へ延びたりはしない。
- `exceptions` は日付／ISO文字列の反復可能オブジェクト。重複は無視し、
  発生日に当たらない例外日も無視する。単一の文字列を渡すのは `ValueError`。
  不正な例外日は、ウィンドウ外であっても `ValueError`。
- `expand_recurrence` は `[window_start, window_end]`（両端を含む）に入る
  発生日を昇順・重複なしで返す。`window_start > window_end` は `ValueError`。
  ウィンドウが `start` より前で終わる場合は空リスト。ただしその場合でも
  ルール自体の検証は行い、不正なら `ValueError`。
- `next_occurrence` は `after` より**厳密に後**の最初の発生日を返す。
  `after` が `start` より前なら最初の発生日。`count` / `until` で尽きた場合や、
  残りがすべて例外日の場合は `None`。任意の探索上限（「5年先まで」等）を
  設けてはならない。

### 3.2 daily

`start` から `interval` 日おき。`by_weekday` / `by_month_day` の指定は
`ValueError`。

例: `start=2026-01-30, interval=3, count=3` → 1/30, 2/2, 2/5。

### 3.3 weekly

- `by_weekday` は 0（月曜）〜6（日曜）の整数のリスト／タプル。既定は
  `[start.weekday()]`。空、範囲外、bool は `ValueError`。重複は除去し、
  曜日順に処理する。`by_month_day` の指定は `ValueError`。
- 週は月曜始まりとし、`start` を含む週を第0週として `interval` 週おきに
  発生する。第0週の中で `start` より前の曜日は発生せず、`count` にも
  数えない。

例: `start=2026-01-07`（水曜）、`by_weekday=[0, 2]`、`interval=2`、
`count=3` → 1/7（水）、1/19（月）、1/21（水）。1/5（月）は開始前なので
数えない。

### 3.4 monthly

- `by_month_day` は既定で `start.day`。1〜31、または月末を表す `-1`。
  0、-2以下、32以上、bool は `ValueError`。`by_weekday` の指定は
  `ValueError`。
- `start` の月を第0月として `interval` か月おきに発生する。指定日がその月に
  存在しなければ月末にクランプする。クランプは毎回アンカー（指定日）から
  計算し直し、ドリフトさせない。`start` より前になる当月の発生は数えない。

例: `start=2024-01-31, count=4` → 1/31, 2/29（うるう年）, 3/31, 4/30。
2月に28日へ寄っても3月は31日に戻る。
例: `start=2026-01-15, by_month_day=10, count=2` → 2/10, 3/10
（1/10 は開始前）。
例: `by_month_day=-1` は毎月の月末（2月は28日または29日）。

## 4. 依存関係・エイジング・繰り返しタスク生成

```python
Scheduler.add_dependency(task_id, depends_on_id) -> bool
Scheduler.remove_dependency(task_id, depends_on_id) -> bool
Scheduler.dependencies(task_id) -> tuple[str, ...]   # 辞書順
Scheduler.dependents(task_id) -> tuple[str, ...]     # 辞書順
Scheduler.blocked_by(task_id) -> tuple[str, ...]     # 辞書順
Scheduler.effective_priority(task_id, on_date, aging_days=7) -> int
Scheduler.ready_tasks(on_date, aging_days=7) -> list[Task]
Scheduler.topological_order() -> list[str]
Scheduler.add_recurring(series_id, title, start, rule, window_start,
                        window_end, priority=3, tags=(), exceptions=(),
                        created_on=None) -> list[Task]
```

### 4.1 依存関係

- `add_dependency(a, b)` は「a は b の完了を待つ」辺を張る。どちらかが
  存在しなければ `KeyError`（自己依存の判定より存在確認が先）。
  自分自身への依存は `ValueError`。既にある辺の再追加は冪等で `False` を
  返し、新規追加は `True` を返す。
- 辺の追加で循環（直接・間接を問わない）が生じる場合は `ValueError` とし、
  辺は張らない。失敗した操作で状態を一切変えてはならない。
- 完了済み・取消済みタスクへの依存も張れる。
- `remove_dependency` はどちらかのタスクが存在しなければ `KeyError`、
  辺がなければ `False`、消したら `True`。
- `blocked_by(a)` は、直接の依存先のうち `completed` でないもの
  （`pending` でも `cancelled` でもブロックする）を辞書順で返す。
  a 自身の状態は問わない。
- `topological_order` は全タスク（状態を問わない）の id を、依存先が
  依存元より前に来る順で返す。同順位の選択は、優先度の高い順、期限日の
  早い順（期限なしは最後）、`seq` の小さい順とする決定的な規則で決める。
  万一循環が存在すれば `ValueError`。空のスケジューラでは空リスト。

### 4.2 エイジングと実行可能タスク

- 実効優先度 = `min(8, priority + max(0, (on_date - created_on).days) // aging_days)`。
  `aging_days` は1以上の整数で、それ以外は `ValueError`（対象が空でも検証する）。
  `created_on` が未来なら待ち日数は0。タスクの状態は問わない。
  存在しないタスクは `KeyError`、`on_date` は ISO 文字列でもよい。
- `ready_tasks(on_date)` は次をすべて満たすタスクを返す: `pending` である、
  直接の依存先がすべて `completed` である、期限がないか `on_date` 以前である。
  並びは実効優先度の高い順、期限日の早い順（期限なしは最後）、`seq` の
  小さい順。間接の依存先が未完了でも、直接の依存先が完了していれば
  実行可能とする（完了操作が依存を見ないため、こういう状態は起こりうる）。

例: 優先度3で30日待ったタスクは `aging_days=7` で実効優先度 3+4=7 となり、
優先度5で今日作られたタスク（実効5）より前に来る。優先度5で100日待っても
実効優先度は8で頭打ちになる。

### 4.3 繰り返しタスクの生成

- 第3節の規則で発生日を展開し、発生日ごとにタスクを作る。id は
  `f"{series_id}#{発生日のISO形式}"`、`due_date` と `occurrence_date` は
  発生日、`series_id` は引数の値、状態は `pending`。
- `created_on` 省略時は `start` を使う（「今日」に依存させない）。
- 既に同じ id のタスクがある発生日は、そのタスクを変更せずに飛ばす。
  戻り値は今回新しく作ったタスクだけを発生日順に返す。同じ引数で再実行
  すれば戻り値は空リストになり、既存タスクは一切変わらない（冪等）。
- `series_id`、`title`、`priority`、`tags`、ルール、例外日などの検証は
  1件も作る前に済ませ、不正なら `ValueError` で何も作らない。
  既存 id で全件飛ばされる場合でも検証は行う。

## 5. 保存形式 v2 と v1 互換

`Scheduler.to_dict()` は今後つねに v2 文書を返す。`Scheduler.from_dict(data)`
は v1 と v2 の両方を受け付ける。`storage.dumps` / `loads` /
`save_scheduler` / `load_scheduler` はこれらに委譲する既存実装のままで、
v2 の書き出しと v1・v2 両方の読み込みができるようになること。

v2 文書の形:

```json
{
  "version": 2,
  "tasks": [
    {"id": "report", "title": "週次レポート", "priority": 3,
     "due_date": "2026-01-17", "tags": ["work"], "status": "pending",
     "created_on": "2026-01-01", "depends_on": ["plan"],
     "series_id": null, "occurrence_date": null}
  ]
}
```

- タスクは挿入順に並べる。各タスクは v1 の全項目に加えて `depends_on`
  （辞書順のリスト）、`series_id`、`occurrence_date` を持つ。
- v2 の読み込みでは `depends_on` の既定は空、`series_id` /
  `occurrence_date` の既定は `None`。任意項目の欠落補完は第2節の v1 規則と
  同じ。`depends_on` 内の重複は除去する。
- 次はすべて `ValueError`: `version` が 1・2 以外（bool・文字列を含む）、
  `tasks` がない／リストでない、タスク項目がオブジェクトでない、
  `id` / `title` の欠落、id の重複、未知の id への依存、自己依存、
  依存の循環、`depends_on` が文字列のリスト／タプルでない、
  `series_id` が空文字列、`occurrence_date` が不正な日付。
- 文書やタスク項目にある未知の項目は、読み込み時に無視する（前方互換）。
  v1 文書に `depends_on` 等が書かれていても無視し、依存なしとして読む。
- 読み込んだタスクの `seq` は文書内の順に1から振り直す。
- 往復保存（v2 を読んで書き出す）で、順序・全項目・依存関係が保たれること。
  v1 を読んで書き出すと v2 になる。

`storage.migrate_v1_to_v2(data) -> dict` は純粋関数として次を満たす。

- 入力は v1 文書のみ。v2 を渡したら `ValueError`（冪等にはしない）。
- 入力を変更しない。未知の項目は落とし、タスク順は保つ。
- 出力は正規化済みであること: id・title は空白除去、タグは小文字化・
  重複除去、日付は ISO 文字列、欠落項目は第2節の既定値で補い、
  `depends_on` は空リスト、`series_id` / `occurrence_date` は `None`。
- id の重複や不正な項目値は `ValueError`。

## 6. 冪等なインポート

```python
import_tasks(scheduler, payload, mode="skip") -> dict
# 戻り値: {"created": int, "updated": int, "skipped": int,
#          "dependencies_added": int}
```

- `payload` は v1 または v2 文書。検証規則は第5節と同じだが、依存先は
  payload 内のタスクだけでなく、既にスケジューラにあるタスクでもよい。
  どちらにもない id への依存は `ValueError`。payload 内の id 重複、
  自己依存、未知の `mode`（`"skip"` / `"update"` 以外）も `ValueError`。
  payload 自体は変更しない。未知の項目は無視する。
- インポートは原子的である。途中でエラーになったら、タスク・依存・状態・
  `seq` の採番まで含め、スケジューラは呼び出し前と完全に同じでなければ
  ならない。循環判定は、既存の辺と今回追加する辺を合わせた全体で行う。
- 新規 id のタスクは payload 内の順に作成する（既存タスクの位置に `seq` を
  消費させない）。`created` はその件数。
- 既存 id のタスクは、`mode="skip"` では一切変更せず `skipped` に数える。
  `mode="update"` では `title` / `priority` / `due_date` / `tags` /
  `status` / `created_on` / `series_id` / `occurrence_date` を payload の値
  （欠落項目は第2節の既定値）で置き換える。ただし正規化後に全項目が
  一致する場合は変更なしとして `skipped` に数え、1項目でも違えば
  `updated` に数える。`seq` はどちらのモードでも保つ。状態の置き換えに
  制限はない（完了済みを `pending` に戻す更新もありうる）。
- 依存辺はタスクの作成・更新の後に、モードによらず和集合として追加する
  （既存の辺は決して消さない）。`dependencies_added` は新規に張られた
  辺の数だけを数える。payload 内で重複した依存指定は1本として数える。
  payload のタスクが、payload 内で自分より後ろのタスクに依存していてもよい。
- payload にない既存タスクには触れない。空の `tasks` は全て0の報告を返す
  （その場合も `mode` の検証は行う）。
- 冪等性: 同じ payload を同じモードで2回インポートすると、2回目は
  `created=0, updated=0, skipped=<payloadのタスク数>,
  dependencies_added=0` になる。

## 7. エラー規約

- 入力値の不正はすべて `ValueError`。存在しないタスク id の参照は
  `KeyError`。この2つ以外の例外を、入力起因で漏らしてはならない
  （`TypeError`、`AttributeError` 等に化けさせない）。
- 失敗した操作（循環になる辺の追加、検証に落ちた繰り返し生成、
  インポート）は状態を変えない。
- 引数として渡された辞書・リスト（`rule`、`payload`、移行対象の文書）は
  変更しない。

## 8. 受け入れ確認の観点

- 月末クランプ（うるう年含む）とドリフトしないこと、週次の開始前曜日と
  `interval`、`count` と例外日・ウィンドウの相互作用、`until` 当日を含むこと。
- 間接循環の検出と、失敗時に辺が残らないこと。
- エイジングの繰り上がりと上限8、期限なしタスクの並び位置。
- v1 サンプル（`data/sample_v1.json`）が読め、書き出すと v2 になること。
  v2 の往復で依存とシリーズ情報が保たれること。移行で入力が変わらないこと。
- インポートの2回目が無変更であること、順序が逆の依存、循環を含む
  payload で何も取り込まれないこと、`skip` と `update` の数え分け。
- 既存機能（第2節）がそのまま動くこと。
