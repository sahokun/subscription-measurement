# Claude Code・Codex・Antigravity のサブスクリプション利用枠を測る

同じ Python 課題を複数のモデルと推論強度（effort）で実行し、週間利用枠の消費とテスト合格率を比較します。主な問いは、Opus の effort を high から medium に下げると、どの程度の成功率を保ちながら利用枠を節約できるかです。Sonnet high も比較対象に含めます。

## 動作確認

Python 3.11 以降の標準ライブラリを使います。リポジトリ直下で次を実行してください。Windows では必要に応じて `python3` を `py` に置き換えます。

```bash
python3 selftest.py
python3 runner.py --dry-run
python3 runner.py --mock --out results/mock-check
python3 aggregate.py results/mock-check.jsonl --include-mock
```

ここまでは Claude Code を呼び出しません。模擬値は記録と集計の確認用です。同じ出力名を使うと記録を追記します。

## Codex と Antigravity

測定する CLI にサブスクリプションでログインし、同じアカウントでの並行利用を止めます。次のコマンドで重量3課題の実行計画を確認できます。

```bash
python3 runner.py --provider codex --tasks billing-bugfix,spec-feature,log-forensics --dry-run
python3 runner.py --provider antigravity --tasks billing-bugfix,spec-feature,log-forensics --dry-run
```

| 指定 | 既定の構成 | 利用率の取得 |
|---|---|---|
| codex | GPT-6.3 Astra medium / low、GPT-6.2 Sol high | app-server の account/rateLimits/read から5時間・週間の使用率を整数％で取得 |
| antigravity | Carbon medium、Neon high、Helium medium | agy usage --json の Gemini Models の残量比率を使用率に変換 |

実測は利用枠を消費します。最初は課題を `interval-merge` に絞り、`--dry-run` を `--execute --i-understand-this-burns-quota` に置き換えてください。課題は隔離した環境で実行してください。Codex は workspace-write とユーザー設定・ルールの読み込みを省くオプションを使用し、Antigravity は accept-edits モードを使います。モデル名は要求した構成を示します。`--single-model` は Claude 専用です。

実行後の反映待ちは既定60秒で、`--settle-seconds` で変更できます。Codex の消費量が表示上ゼロでも、1ポイント未満の変化があり得ます。Antigravity は同じ時点でも新旧の値を不規則に返すため、8回読んで最大値を採ります。使っていない間に値が下がることもあり、更新の最小単位も不明なため、誤差幅は表示しません。出力先と集計はサービスごとに分け、月額は `aggregate.py --monthly-fee` で指定してください。API換算額など取得できない値は表で「-」と表示します。

### Antigravity を Docker で隔離する

`agy` は非対話モードでシェルコマンドの確認を自動で拒否し、その時点で課題を打ち切ります。課題を解かせるには全操作の許可が必要なため、Docker コンテナの中だけで許可します。Linux と Docker が必要です。

```bash
docker build -t subscription-measurement-agy -f docker/agy.Dockerfile docker
docker/agy-login.sh
python3 runner.py --provider antigravity --agy-image subscription-measurement-agy \
  --tasks billing-bugfix,spec-feature,log-forensics --dry-run
```

ログインは初回だけ必要です。認証情報は Docker ボリューム `subscription-measurement-agy-home` に保存されます。課題ごとに空のホームで起動し、見せるのは作業コピー、`agy` 本体、この認証情報、会話記録の出力先だけです。コンテナ内の `agy` は認証情報を読むことができ、インターネットにも接続できます。会話記録は `results/work-…/<実行ID>-transcript/` に残り、使用モデルと権限拒否の有無を確認できます。

### Codex を Docker で隔離する

Ubuntu の AppArmor 制限などで Codex 内蔵の `bwrap` サンドボックスが使えない場合、同じイメージで `--codex-image` を指定すると Docker コンテナ内で `--dangerously-bypass-approvals-and-sandbox` を使って実行できます。利用枠の読み取り（`account/rateLimits/read`）はホスト側で実行します。

```bash
python3 runner.py --provider codex --codex-image subscription-measurement-agy \
  --tasks billing-bugfix,spec-feature,log-forensics --dry-run
```

課題ごとに空の tmpfs ホームで起動し、作業コピー、`codex` バイナリ群のあるディレクトリ（`codex-code-mode-host` を含む、読み取り専用）、`~/.codex/auth.json`（読み取り専用でマウントし tmpfs にコピー）だけを見せます。`codex exec --json` の生出力は `results/work-…/<実行ID>-codex.jsonl` に残ります。

## Claude Code の本測定

サブスクリプションでログインした Claude Code が必要です。既定のモデル ID は `claude-opus-5-6` と `claude-sonnet-5-6` です。利用できるモデルは環境で確認してください。構成を変更する場合は `--config opus-medium=opus:medium --config opus-high=opus:high --config sonnet-high=sonnet:high` のように指定します。実行後は JSONL の `model_usage` で使用モデルを確認してください。

**以下のコマンドは利用枠を消費します。** 最初は `--tasks interval-merge --blocks 1` で接続と採点を確認してください。生成された Python コードを自動実行するため、機密ファイルにアクセスできない使い捨ての環境を推奨します。課題のコピー先は実行環境と同じ権限で動きます。

```bash
python3 runner.py --execute --i-understand-this-burns-quota \
  --tasks billing-bugfix,spec-feature,log-forensics --blocks 2 --shuffle
```

この例では3構成で各3課題を2回ずつ、計18回実行します。終了時に表示される `python3 aggregate.py results/run-….jsonl` を実行すると比較表が出ます。CSV も同時に保存します。作業コピー、テスト出力、測定記録を含む `results/` は Git の対象外です。

## Claude Code で単一モデルを比較する

`--single-model` を指定すると、課題を実行する Claude Code に `--setting-sources project,local` を渡します。ユーザー設定のエージェント、フック、権限ルールも読み込み対象から外れるため、隔離した実行環境で使ってください。課題ごとに Agent と Task ツールを禁止し、組み込み Advisor も無効にします。

次のコマンドで Sonnet high の実行計画を確認できます。

```bash
python3 runner.py --single-model --config sonnet-high=claude-sonnet-5-6:high --tasks interval-merge --dry-run
```

実測時は `--dry-run` を `--execute --i-understand-this-burns-quota` に置き換えます。軽量課題の合格と JSONL の `model_valid` が true であることを確認してから、全構成に同じオプションを付けて重量課題を実行します。

完全なモデル ID を指定してください。各課題の `model_usage` のキーが指定 ID だけの場合に検査を通過します。欠落や別モデルの使用があると、集計時に該当ブロック全体を除外します。課題ごとの測定でも除外単位は同じです。除外後に構成間の課題や反復数が揃わない場合は比較を中止します。通常測定と単一モデル測定は別ファイルに保存し、別々に集計してください。

## 課題セット

再現可能なPython課題7件です。**軽い4件はパイロット用**（枠読み取りやモデルIDが通るかの動作確認）、**重い3件が本測定用**です。本測定では `--tasks billing-bugfix,spec-feature,log-forensics` で重い3件だけを指定してください。

### パイロット用（軽い4件）

単一ファイルのスタブ実装で、文脈が小さく消費は固定費に支配されやすいため、本測定の主指標には使いません。

| 課題 | 内容 |
|---|---|
| interval-merge | 区間の統合（接する区間・長さ0・不正入力） |
| csv-ledger | CSV台帳の集計（Decimal・重複ID・返金・不正行） |
| cron-next | cron式の次回実行時刻（ステップ・曜日OR条件・うるう年） |
| rate-limiter | トークンバケット（補充・容量上限・時刻巻き戻し・非破壊な残量確認） |

### 本測定用（重い3件）

性質の違う3件で、探索量・文脈量・テスト往復がeffort差に出るよう設計しています。難易度目標はOpus mediumの成功率50〜80%程度で、highで上がる余地があることです（モデル実測ではなく、エッジケース数と探索量からの設計目標です）。

| 課題 | 内容 | 規模 |
|---|---|---|
| billing-bugfix | 複数モジュールの課金コードに潜む8件のバグ修正（丸め・日割り境界・DST・冪等キー・状態遷移・クーポン期限・月末アンカー・クレジット適用順序）。仕様READMEと失敗する可視テスト付き | Python 10モジュール |
| spec-feature | 仕様に沿って繰り返し処理、依存関係、優先度調整、保存形式の移行、冪等なインポートを実装 | 仕様書と既存コード |
| log-forensics | ログから重複排除、日付境界、時計のずれ、遅延イベントの問題を特定して修正 | ログ16,979行、約2.8 MB |

## 測定条件と結果の読み方

- 同じアカウントの並行利用を止め、週間枠のリセットを避けてください。CLI のバージョン、権限、フック、課題と反復回数を揃えます。`--shuffle` で構成の順番を変えられます。既定の乱数シードは 42 です。
- 既定では同じ構成で選択課題を一巡する前後に利用率を読みます。課題別に測る場合は `--measure run` を指定します。集計表の消費量は課題あたりの平均です。
- 自動取得には Claude Code の `get_usage` を使います。終了後の最初の読み取りからさらに `as_of` が進むまで待ちます。CLI の応答形式に依存するため、取得できない場合は対話端末で手入力に切り替わります。`--manual-usage` では最初から手入力、`--no-manual-fallback` では取得失敗時に停止します。
- 週間利用率が 12.3% から 12.8% に増えた場合、消費量は 0.5 ポイントです。前後の読み取りが 0.1 ポイント刻みなら、差の丸め誤差は最大 ±0.1 ポイントと見積もります。手入力では ±1 ポイントです。表示する誤差には試行間のばらつきや反映遅延を含みません。差が小さいときは一度に測る課題を増やしてください。
- 通常の2倍の週間枠が適用されていると確認できた場合だけ `--double-quota yes` を指定すると、差と丸め誤差を2倍して通常枠に換算します。
- 成功には CLI の正常終了と課題別テストの全件合格が必要です。テストは作業コピーの外に置きます。合格率はこの7課題で検査する範囲の指標です。失敗理由とトークン内訳は JSONL で確認できます。
- 週間枠を毎週使い切ると仮定し、月額 × 課題あたりの消費ポイント ÷ (100 × 月あたりの週数) で費用を配分します。既定は月額20米ドル、4.345週で、`--monthly-fee` と `--weeks-per-month` で変更できます。成功1件あたりの費用はこの値を成功率で割ります。成功ゼロなら算出できません。API 換算額は CLI の `total_cost_usd` を別に表示します。未使用枠や5時間枠の制約によって実際の負担は変わります。

## ライセンス

[MIT License](LICENSE)
