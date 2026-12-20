# 写真から食事明細を記録する

既定は OFF。これは調査・レビュー用の変更で、単体で main を配備してはいけない。現行の Windows 起動コード、Durable Object とその実行者制御、既存 ACL 修正は main に揃っていない。業務データは Notion、処理中画像・再試行・費用証跡はその PC の保護された state ディレクトリに置く。常駐、D1、Webhook、追加タスク、Cron はない。

## 対象と時刻

既存の Windows 写真ジョブが毎朝 05:21 JST に PowerShell → Node → Health Worker の順で前日の写真を Daily Log に添付する。日時指定は date と execution_date が共に実行日。両方の値が異なる場合、不正日、target_date 指定を拒否する。対象範囲は前日 05:00 以上、実行日 05:00 未満。旧添付は Dropbox の server_modified 基準。LIVE の写真は Dropbox から上限付き JPEG プレビューを取り、メタデータを落とし Notion 内部ファイルにする。プレビュー不能時は公開共有に切り替えない。OFF/SHADOW の既存添付処理には、従来の共有リンク作成経路が残る。今回そこへ実写真は渡していない。

Windows 側は同じ起動の末尾で Python を一度だけ実行する。Worker の添付ジョブは再起動しない。既存の状態確認、手動日付、再実行、DryRun では PFC は起動しない。通常の応答エラーなら添付と独立して動くが、ラッパー起動失敗や強制終了時は次の正常起動まで遅れる。別途 Dropbox の読み取り専用 cursor で差分を取得し、初回起動時刻より前の受信分は解析対象外。年初45日間は前年度フォルダも確認する。受信日と食事日が違っても撮影時刻、端末更新、受信の順で集計。オフセットなしの EXIF は JST とする。05:00 は新しい食事日。新着の登録は次回起動時。即時化は別途、既存の起動条件を差分通知などに変更する承認と検証が必要。

## 配備候補を組み立てる手順

1. 配備ベース 6cc8bbe の独立コピーで検証する。現地の scripts/windows/Common.ps1 の ACL 差分を保つ。現地または GitHub main に対する全面上書きは禁止。既存の Worker 実版とバインディングも別途エクスポートして比較する。利用可能なのは配備された Windows ディレクトリのソースと Worker 応答で、リモート Worker のバイト一致は未確認。
2. この PR の pfc ディレクトリ、workers/src/services/meal_widget.ts と tests/meal_widget.test.mjs をそのコピーの同じ場所に新規配置する。下記3差分は **配備ベース専用**。PR の main 側に重ねて適用しない。差分が合わなければ中断する。

```powershell
git apply --check pfc/worker-overlay.patch pfc/widget-route.patch pfc/windows-overlay.patch
git apply pfc/worker-overlay.patch pfc/widget-route.patch pfc/windows-overlay.patch
npm ci --ignore-scripts
npm test
npm run test:worker-local
npx --yes --package typescript tsc --noEmit --strict --allowJs --allowImportingTsExtensions --target es2022 --module esnext --moduleResolution bundler --lib es2022,webworker workers/src/routes.ts
```

3. 日記は [連携PR](https://github.com/mizuidekazuhiro/notion-diary-automation/pull/372) の Worker と Windows Python 変更を一緒に確認する。Windows 独自のメール履歴・睡眠再読取差分を保持。切替日以降のみ通常取込の栄養上書きを止める。既存のAPP_USAGE集計、学習、睡眠、体重、Source、サプリ、運動、支出は PFC の書込対象外。
4. PowerShell の実行ユーザー専用 ACL を持つ既存 state の外部設定 pfc.json に config.example.json を複製する。python は専用仮想環境の python.exe の絶対パス。既存 secrets の同一アカウント DPAPI SecureString ファイルを利用し、名前は PFC_NOTION_TOKEN、PFC_DROPBOX_ID、PFC_DROPBOX_SECRET、PFC_DROPBOX_REFRESH、課金時だけ PFC_OPENAI_KEY、LIVE のみ PFC_SYNC_TOKEN に .clixml を付ける。アプリ専用の Dropbox 読取権限に限定する。Notion は親と対象DBのみを共有し、読取・挿入・更新を付与する。試験用と本番用を分離。キー、ローカル設定、台帳、写真をリポジトリへコピーしない。CLI 用は対応する環境変数を安全なランチャーから渡す。Notion API は 2025-09-03。
5. 通常のモック試験は Python 3.13、Node 24 で行う。次の最初の4コマンドはリポジトリ直下で実行できる。init 以降は承認された隔離ディレクトリと試験環境だけで実施する。設定なしの run は使わない。

```powershell
python -m pip install -r pfc/requirements.txt
python -m unittest discover -s pfc -v
python pfc/job.py schema
python pfc/job.py run --config pfc/config.example.json
python pfc/job.py init --config $settings
python pfc/job.py migrate --config $settings
python pfc/job.py migrate --config $settings --apply-test-parent $testParent
python pfc/job.py migrate --config $settings
python pfc/job.py status --config $settings
```

init は初回一度だけ。migrate は通常差分表示のみ。明示した test 親と設定 parent が一致し environment=test、mode=SHADOW の場合だけ、直下の Meal Master [TEST] と Meal Log [TEST]、足りない列を追加する。同名複数・異なるDB・型違いは停止。返された DB ID を master_db/log_db、データソース ID を master/log に設定。health_db/health は LIVE 専用。確認用に再び差分を表示し add が空であることを確認する。実DB書込のタイムアウト後は親の子一覧を確認してから再開する。LIVE は作成機能を設けていない。承認後に schema の定義で標準名の2DBを作り、関連列のプレースホルダーを実IDに置き換える。親・データソース、Health condition の Name/title、Date/date、4数値列を毎回照合する。

## Notion の使い方

- Meal Master の必須運用列は料理名、基準量（正数）、単位、根拠、使用中。Protein/Fat/Carb は g、Kcal は kcal。0 と未入力を区別。材料の記入は任意。例は弁当、1食、550/50/10/65、本人、使用中。作り置き 800g の全量を入力し、摂取 200g なら倍率 0.25。別名は読点・カンマ・改行で区切る。調理状態を揃え、商品はブランド・規格・国・版も一致させる。公式は確認日と official_hosts 許可リスト上の HTTPS URL が必要。完全一致ID は例外的に、写真全体が本人登録1単位と確定した Dropbox content_hash に限る。自動で固定値に昇格しない。
- Meal Log は料理ごとに1行。非公開参照には Dropbox ID、取込情報に版・日時根拠・受信日時、明細IDに内容ハッシュと枝番を保存。マスターとの関連と採用時点の基準4値を保存する。倍率または修正Kcal/修正Protein/修正Fat/修正Carb を入力するとこの DB 内の表示用数式が反映する。修正列は倍率適用後の絶対値で、0も指定可能。Health と日記の数値型は不変。明細を削除せず状態を除外にする。集計日の修正は新旧両日を再計算。自動処理は既存の料理・量・状態を上書きしない。修正保護時は関連も更新しない。取込完了・最終同期・日次集計はシステム用。根拠は栄養素別に本文にも記入。
- 合計は採用・暫定のみ。暫定には目視量・取り分・残量の不確かさを含む。カロリーとPFCはそれぞれ合計の最後に小数第1位へ丸める。3分未満で同じ料理名の組合せなら撮り直し候補として保留。別日・別内容は別食。画像の外見だけで削除しない。別添えは独立、弁当内の品は親に包含。識別・包含の正しさは実写真未測定。
- 「本日の食事」はテーブル、集計日を食事日に絞り、取込完了、食事日時昇順。Notion の「今日」は 0 時に変わるため 0〜5 時は前日を選択。「料理アルバム」はギャラリー、カードに写真、時刻、料理名、4値、根拠を表示。画像は通常 Daily Log の非公開添付に集約し、明細は非公開参照を使用。写真列のカバーは必要時に手動指定。「見直し候補」は状態が暫定・保留・失敗または取込未完了。「取込管理」は写真IDでグループ化し、明細ID、理由、取込情報、最終同期を表示。

## 設定と安全な検証

start_at はオフセット付き日時、cutover は JST 食事日 YYYY-MM-DD。worker 側 PFC_MODE と PFC_CUTOVER_DATE も両リポジトリで揃える。LIVE の diary_origin は日記 Worker の HTTPS オリジンのみ。専用 PFC_SYNC_TOKEN は32文字以上で他の鍵から独立させる。日記側 PFC_HEALTH_DATA_SOURCE_ID と PFC_DAILY_DATA_SOURCE_ID および既存DB設定を事前確認。Health の4値を再読込後に限り日記 Worker の /execute/api/daily_log/sync_meal_pfc へ送る。日記が未作成、対象日複数、旧値不一致の場合はその日のみ保留。最後の除外は当処理の旧値と一致する場合だけクリア。同期にメール送信は含めない。LIVE の既送信日は他の理由による更新版も抑止する。

1. trial=true、paid=true、SHADOW、test に限り、明示的に外部送信を許可した試料を1枚だけ下記で検証する。通常 run はこの設定で有料取込を拒否する。実際の試料がなければ実行しない。顔、レシート、個人情報のある画像は対象外。EXIF 除去では画像に写り込んだ個人情報は隠れない。

```powershell
python pfc/job.py trial --config $settings --approved-fixture $approved
```

2. 7日間の並行試験は専用テスト Dropbox と2つの [TEST] DB を使う。trial=false への移行と通常課金は別途承認後のみ。移行時にも同じ PC、同一台帳を使用。1日目は既存分0件と新着、2日目は複数品と倍率、3日目は表示とマスター、4日目は再送・途中失敗、5日目は遅着と日付移動、6日目は最終除外と上限、7日目は合計と日記の契約試験を確認する。毎日、実行者・追加数・保留理由・未精算・正解付き試料の誤差・既存の配信件数を記録する。既存本番行の変更、二重課金、重複明細、未説明の差があれば移行を保留。7日実績は未取得。
3. 承認後の切替は試験と異なる2DB、environment=production、LIVE、新しい開始日を使用。正しい Health が見えなければ停止。Windows 台帳の識別情報が変わる移設・設定変更では勝手に再初期化しない。既存 iPhone 自動保存先と外部送信可否も先に確認する。
4. Widget は Health Worker に PFC_READ_TOKEN（別の32文字以上のランダム値）と PFC_LOG_SOURCE（Meal Log のデータソースID）を設定。Scriptable の Keychain に mealOrigin と mealRead を保管し Scriptable.js を利用。GET /api/meal-pfc/today は JST 5時境界で最新の確定同期スナップショットだけを返す。目標なし。100行超、更新途中、件数・時刻不整合では確認中。表示から AI を呼ばない。

## 料金と監視

[モデル](https://developers.openai.com/api/docs/models/gpt-5.6-luna)、[料金](https://developers.openai.com/api/docs/pricing)、[画像](https://developers.openai.com/api/docs/guides/images-vision)、[検索](https://developers.openai.com/api/docs/guides/tools-web-search) を 2026-12-20 に照合。推奨は GPT-5.6 Luna 標準、1画像1回、再読取・自動検索なし。画像の課金上限算定に公開パッチ倍率を使えるモデルを選択。1024角以内に縮小し最大1024パッチ × 1.2 を切上げて1229入力トークン。画像以外は固定指示とスキーマだけ。8192入力、2048出力で先に予約し、実際の usage で保守的に精算する。価格・為替は設定値で、標準プラン以外や外貨の実請求額を保証するものではない。モデル変更は単価・上限の再検証と許可リスト更新が必要。30日で価格承認が失効する。適用単価の上昇、換算レート、税・手数料が余裕を超える前に設定を更新する。

|仮定|費用|
|---|---|
|入力 $0.20/百万、全量を1.25倍の書込単価で計上。USD換算160円、さらに25%余裕|画像1229で0.06145円、テキスト1271で0.06355円|
|出力 $1.20/百万、600トークン|0.144円|
|検索アクション・検索内容・再読取・有料再試行・追加インフラ契約|各0円。ツール自体を渡さない。既存枠内を想定|
|マスター50%、検索0%、全写真で識別1回の保守的概算|1枚0.269円、90枚24.21円、150枚40.35円|
|1回最大予約|0.90112円。月500円、初回試験累計30円は引下げのみ|

status の months は JST 月、予約行数、精算済み・未精算の各マイクロ円。SQLite は事前予約・費用・解析結果・水位を保存する。画像の BLOB は登録まで。未精算を自動再送せず、月末3分は新規予約を止める。前月受信分は通常の朝実行を含む26時間までの初回のみ、過去の予算保留は繰り越さない。料金不備・上限時も確定済みや完全一致は無課金。保留行の確認は必須承認フローではない。API 429は次回に読み直し、応答不明の POST は ID 再照合で見つからなければ保留。ページ作成の応答不明、未精算、重複日、差異は自動でリセットしない。単一PC、単一台帳が前提。別PC実行、Notion同時編集、送信直後の障害には分散トランザクション保証がない。

## 切戻し

切替前に旧版・各設定・DBスキーマと対象日4値・保護されたローカル台帳を保全。失敗時は PFC だけを OFF にし、既存タスクを止めない。日記と Health の設定・旧 Worker・Windows コードを揃えて戻す。独立コピーで git apply -R --check に続き -R を3差分に対して実行し、新規ファイルを含め旧版との一致を確認する。台帳を消さず、現在値と当処理の最終値が一致する日だけ個別復旧を検討する。過去一括解析、旧数値の一括上書き、メール再送は禁止。
