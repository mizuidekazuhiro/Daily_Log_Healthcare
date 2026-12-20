# 写真から食事明細を記録する

既定は OFF。これは調査・レビュー用の変更で、単体で main を配備してはいけない。現行の Windows 起動コード、Durable Object とその実行者制御、既存 ACL 修正は main に揃っていない。業務データは Notion、処理中画像・再試行・費用証跡はその PC の保護された state ディレクトリに置く。常駐、D1、Webhook、追加タスク、Cron はない。

## 対象と時刻

既存の Windows 写真ジョブが毎朝 05:21 JST に PowerShell → Node → Health Worker の順で前日の写真を Daily Log に添付する。日時指定は date と execution_date が共に実行日。両方の値が異なる場合、不正日、target_date 指定を拒否する。対象範囲は前日 05:00 以上、実行日 05:00 未満。旧添付は Dropbox の server_modified 基準。LIVE の写真は Dropbox から上限付き JPEG プレビューを取り、メタデータを落とし Notion 内部ファイルにする。プレビュー不能時は公開共有に切り替えない。OFF/SHADOW の既存添付処理には、従来の共有リンク作成経路が残る。今回そこへ実写真は渡していない。

Windows 側は同じ起動の末尾で Python を一度だけ実行する。Worker の添付ジョブは再起動しない。既存の状態確認、手動日付、再実行、DryRun では PFC は起動しない。通常の応答エラーなら添付と独立して動くが、ラッパー起動失敗や強制終了時は次の正常起動まで遅れる。別途 Dropbox の読み取り専用 cursor で差分を取得し、初回起動時刻より前の受信分は解析対象外。LIVE だけは年初45日間に前年度フォルダも確認する。受信日と食事日が違っても撮影時刻、端末更新、受信の順で集計。オフセットなしの EXIF は JST とする。05:00 は新しい食事日。新着の登録は次回起動時。即時化は別途、既存の起動条件を差分通知などに変更する承認と検証が必要。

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
4. PowerShell の実行ユーザー専用 ACL を持つ既存 state の外部設定 pfc.json に config.example.json を複製する。python は専用仮想環境の python.exe の絶対パス。既存 secrets の同一アカウント DPAPI SecureString ファイルを利用し、名前は PFC_NOTION_TOKEN、LIVE 専用の PFC_DROPBOX_ID、PFC_DROPBOX_SECRET、PFC_DROPBOX_REFRESH、PFC_SYNC_TOKEN、SHADOW 専用の PFC_TEST_DROPBOX_ID、PFC_TEST_DROPBOX_SECRET、PFC_TEST_DROPBOX_REFRESH に .clixml を付ける。アプリ専用の Dropbox 読取権限に限定する。Notion は親と対象DBのみを共有し、読取・挿入・更新を付与する。試験用と本番用を分離。キー、ローカル設定、台帳、写真をリポジトリへコピーしない。CLI 用は対応する環境変数を安全なランチャーから渡す。Notion API は 2025-09-03。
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

### 無課金での準備

既定は mode=OFF、paid=false、live_ai=false。写真だけで利用する通常経路と検証経路を分ける。

|入口|新規解析の条件|結果|
|---|---|---|
|trial|手動の外部送信許可、試験画像のハッシュと正解、SHADOW・test・trial=true・paid=true|試験キャッシュだけ。累計30円以内|
|run / SHADOW|無料。完全一致または trial キャッシュ。paid=true の通常実行は拒否|TEST 2DB と隔離台帳。未知はIDを保持|
|run / LIVE|無料の完全一致・LIVE キャッシュ。新規有料解析は別途本番許可後のみ|料理別 Meal Log → Health → 既存日記同期。毎食の承認、正解入力、店舗登録は不要|
|rehearse / stability|ネットワーク不要。合成入力と一時ストレージ|接続・実写真精度の実績には含めない|

### 将来の本番許可と停止

今回の許可では実行しない。本番切替と課金を承認した時だけ、Windows実行者の同一の保護済み state 内で登録済みの meal.sqlite3 を継続使用する。別ディレクトリで試験枠を初期化しない。試験とLIVEの設定ファイルは同じ台帳の隣に置き、朝ジョブが読む pfc.json は切替直前までOFFを維持する。実行者用の PFC_LIVE_OPENAI_KEY.clixml は本番権限で別途保護し、試験用キーを自動流用しない。

1. 実行者、Windows配備差分、対象DB、料金、既存ジョブの切替条件を照合する。mode=LIVE、environment=production、trial=false、paid=true、live_ai=true、folder=/{year}_meal、test_folder_id は空欄。config.example.json の日付・対象ID・日記転記先を環境ごとに指定する。
2. 有料許可前にカーソルを確定する。初回の取得ではそれ以前の画像を対象外にする。翌年の新フォルダは初期化の繰返しを避け、前回起動後の到着を識別する。実行者に割り当てた同一の PFC_DROPBOX_ID と PFC_DROPBOX_REFRESH を安全なプロセス環境から与え、承認後に限り `python pfc/job.py authorize-live --config $live --approve-new-photos` を一度実行。台帳に許可時刻、設定・接続元の照合値、月上限を記録する。許可登録自体はAIを呼ばない。
3. 以後、既存の起動経路が run を実行する。許可後に届いた直下の新着に限り、26時間以内の初回だけ最大額を予約する。月枠は全モードの実行を合算する。上限の増額・接続元や対象変更時は再承認が必要。試験と同一の画像、未精算、価格期限切れ、キー不備、予算不足は送信せずIDと理由を保持。予算不足で止めた分は翌月へ自動繰越しない。new_inferences は新規の送信試行、cache_replays は保存応答の再利用、duplicates は同一画像等の再投入。タイムアウトの未精算は自動再送しない。
4. 停止は `python pfc/job.py revoke-live --config $live` と live_ai=false、paid=false。PFC 全体を止める場合は mode=OFF。既存タスクと台帳は残す。過去の試験結果を本番行へ移さない。

`python -m unittest discover -s pfc -p test_live.py` は本物と同じ job.main の run、権限判定、画像洗浄、予約、APIリクエスト組立、集計と日記転記を通す。外部境界だけを疑似応答と一時保存に置換。初見1回、再送0回、別日の別画像、キャッシュ再生、月・年の境界、未精算、許可失効を検査する。実写真の精度は含まない。


```powershell
python pfc/job.py rehearse
python -m unittest discover -s pfc -v
```

一時領域の合成画像、模擬Dropbox・Notion・AIだけで実行する。初回空振り、04:59と05:00、複数品、再送、429による中断、再起動、倍率編集、タイムアウトと翌日の未精算停止、0訂正を含む。simulated_days=7、observed_days=0。mock_unsettled は障害注入件数。実費・本番記録には加えない。

### 許可済みの試料だけを単発で評価

- 実行者専用の保護された同一ディレクトリに設定と meal.sqlite3、meal.armed を保管。旧台帳があればそのまま使う。新規時だけ init。PC共有の Windows ProgramData 下 DailyLogHealthcare/state は事前に実行者・SYSTEM だけが変更できるように管理する。bind-billing は paid=false の状態でこの台帳を一度だけ登録する。既存の pfc-billing.json は置換不可。新しい台帳やコピー、別ユーザーで課金を再開しない。有料予約ごとに台帳と登録ファイルの照合値を同時期に更新する。片方だけを古い版へ戻した場合や更新途中の障害では新規課金を止める。両方が同じ時点へ戻る場合は検出できないため復元時には請求との突合が必要。保存済みの未精算は自動解除しない。PC移設、バックアップ復元、登録中断時は証跡と請求を照合し、解決するまで課金を止める。
- `$settings` は SHADOW、test、trial=true、paid=false。単発専用の `$trialSettings` は同じフォルダで paid=true だけ変更し、通常運転に渡さない。承認済みキーを単発プロセスの PFC_OPENAI_KEY にだけ渡す。月上限500円以内、全月合算で30円以内。設定で下げられる。旧版の trial=false の費用も保守的に含める。新しい live: の費用は月枠のみに含める。料金の再確認と上限検証を先に行う。
- 本人が外部送信を許可した個人情報のない試料に限定。顔や伝票の写り込みは EXIF 除去で消えない。正解ファイルは truth.example.json をGit外に複製。image-id で得た内容ハッシュ、allow_external、kind と料理別の摂取量・根拠・摂取4値を入力。未知の栄養値は null、実測ゼロは 0。分量不明なら amount=null。aliases、brand、spec、country、version、stage は必要時に指定。master_id は期待するマスター行ID、明示的な null は不一致を期待、未指定は採点外。
- 重量確定・表示なしは weighed。文字読取りは label とし、正解行に例として `"label_basis":100,"label":{"Kcal":200}` を追記する。150g完食なら摂取正解は300。文字の一致と最終値の一致を分ける。非食品は non_food と空配列。正解なしは functional と truth=null で保存済み応答の機能試験だけ可能。値のないデザートは精度の分母に入れない。正解は推論リクエストに含めない。

```powershell
python pfc/job.py bind-billing --config $settings
python pfc/job.py image-id --approved-fixture $approved
python pfc/job.py trial --config $trialSettings --approved-fixture $approved --truth $truth
python pfc/job.py evaluate --config $settings --truth $truth --with-test-masters
python pfc/job.py evaluate --config $settings --image-id $imageId
python pfc/job.py status --config $settings
```

evaluate は保存済み応答を再利用。--with-test-masters の場合だけ TEST のマスターを読み、現時点の値で再計算する。過去明細は更新しない。既定はマスターなしのローカル計算。旧形式を調べる場合は --legacy で由来未確認として評価のみ。AI単体は提供全量の表示または推定、最終値は倍率とマスター反映後。料理の対応は正規化した名前と指定された商品条件で判定。複数候補は未一致。料理順の番号、取りこぼし、余分な検出、マスター誤一致、根拠、量、kcal絶対誤差、PFCの符号付きg差、項目別の有効件数と平均絶対誤差を返す。正解0では割合を出さない。1枚は1試料の結果に限る。

### 7日間の安定性と実写真の精度

- **ローカルの無課金安定性** は承認後の定時実行ごとに `python pfc/job.py stability --stability-dir $isolated` を1回。実行者だけが書ける試験専用の空ディレクトリを使う。模擬7シナリオを毎回一時領域で検証し、JSTの実行日別に成功記録を残す。重複日は1日、欠日は連続日数を区切る。私有写真・正解・Dropbox・Notion・有料キーは不要。日付別記録だけでは定刻実行を保証しないため起動履歴と突合する。コマンド自身は定期登録しない。
- **実接続SHADOW** は後述の専用接続を用意し、合成画像の完全一致IDを隔離された試験マスターで使うことも可能。TESTへの試験データ追加は別途許可後のみ。既存の2組は変更しない。
- **実写真の精度** は送信許可のある表示明瞭な1商品から。表示の単位、内容量と実際に食べた量を確認し、基準量当たりの文字と摂取量補正後の正解を別々に記録する。正解不明なら既存応答の機能確認に限る。実7日間の開始条件にはしない。

### 実7日間の開始条件と運転

試験Dropboxの認可範囲・専用接続は未確認。実際の起動は別途承認後。専用アプリフォルダの読取接続を優先する。SHADOW は非共有の `/pfc_shadow_test` 直下だけを許可。test_folder_id に照合済みのフォルダIDを設定する。実行前にアプリとアカウント、対象フォルダ、TEST親・2DB・データソースを確認する。LIVE は test_folder_id が空で `/{year}_meal` だけ。対象変更時の target_changed、カーソル失効は自動で上書き・走査しない。旧状態を残して差異を照合する。

朝タスクに組み込まず、試験専用環境で `python pfc/job.py run --config $settings` を実行する。初回成功後に許可済み試料を追加する。初回は最新カーソルだけを取得し、それ以前に置いた写真は対象外。専用ID shadow-v2- と台帳の作成証跡で識別し、既存2組・ビュー・列を触らない。事前に単発試験した同じバイト列、または本人登録の完全一致で試験可能。未解析写真を通常運転で有料送信する機能はない。

実日の各回で status の last_run と台帳内の実行履歴を確認。JST時刻、新着・再送・作成数、未処理理由、today の当日費用と charges の累計・未精算、本番書込試行数を記録する。1日目は新着なし、2日目は複数品、3日目は倍率、4日目は再送、5日目は日付移動、6日目は除外、7日目は再起動後の再集計を確認する。障害注入はモック限定。上限・未精算・接続先不一致・本番書込み・重複の有無を日ごとに確認し、異常時は切替保留。定時7日間の実績はまだない。

### 照合と切替の制約

料理名・別名は全半角、英字大小、余白を正規化。人前と食、グラムとg、調理済みと調理後など同義だけを扱う。個数から重量は作らない。分量や取り分の不確かさは暫定として加算。不正構造・非食品・撮り直し候補・未精算は別扱い。参考写真の類似検索は未実装。完全一致ID以外の撮り直しは料理識別が必要。全マスター画像は送らない。

### 一般Web検索と既存TESTでの履歴確認（2026-12-20）

写真の取込時に自炊マスター・現物表示・履歴・無料カタログを先に処理する。値が足りない場合は `history.Products` から `public_index.lookup` を呼ぶ。通常のSHADOW、OFF、未承認LIVEは一般検索を呼ばない。将来LIVEで使用する場合の設定例は以下の通り。対象ホストと追加ブランドもLIVE許可に結び付ける。変更後は従来の明示承認が必要。検索停止は web_search=false、PFC全停止は mode=OFF。旧DBの変更は不要。

```json
{
  "web_search": false,
  "catalog_search": false,
  "official_hosts": ["www.sej.co.jp", "www.matsuyafoods.co.jp", "www.mcdonalds.co.jp", "www.nissin.com"],
  "web_brands": {}
}
```

- 一般検索はYahoo! JAPANの公開検索結果から一致する公式ドメインの詳細ページを選ぶ。検索は1写真につき最大1回、詳細のGETも最大1回。無料カタログは別枠。403・429ではリダイレクト、代理取得、自動再試行をしない。通信・構造・照合の失敗時は記録を続け、同一商品での空振りを原則24時間抑制する。
- `web_search.py` の確認済みブランドと設定上の許可ホストの両方に合致し、料理名を食品語彙だけで構成できるときに限定する。送信するのは公開ホスト、商品名、必要な規格と固定の検索語。画像、全文OCR、支払い、位置、撮影日、日記は送らない。接続先には検索語と通常の通信情報が分かる。既存カタログにない事業者も対象。追加の公式ドメインを設定する場合は web_brands に公開ブランドとホストの対応を置く。未確認ブランドや語彙の対象外は推定扱い。
- 名称、HTTPS出典、サイズ、基準量、単位、栄養素名と値域を確認する。対応する形式は単一商品の構造化栄養成分、サイズ別メニュー、国内おにぎりの単品栄養表。候補が複数、別規格、改訂疑い、現物表示と矛盾、根拠が材料説明だけの場合は上書きしない。ページ内の命令を実行しない。検索結果のHTMLや各社の表示形式が変わると取得できなくなる。
- 一般検索の自動経路は無料GETだけ。未精算時も費用0円の処理を継続できる。Web有料送信は使用量検査の異常後に取り外した。既存の画像課金も未精算解消まで止まる。課金台帳には有料試験時の上限・使用量と未精算を保持する。新しい台帳で再開しない。

#### 実測と再現

`$ledgerSettings` は既存の検証台帳に隣接するOFF・test・trial=true・paid=false設定。`$testSettings` は既存のSHADOW・test・paid=false設定。TESTの親と2DBは固定した照合値で確認し、データソース、名称、列も検査する。TEST用Notion接続を使用。試料は公開商品名と規格のみでURL・栄養値は渡さない。

```powershell
python pfc/job.py web-trial --config $ledgerSettings --test-config $testSettings --product matsuya
python pfc/job.py web-trial --config $ledgerSettings --test-config $testSettings --product sej --index-query
```

後者は公開用の検索語を出力する。補助検証ではCodexの公開検索結果からタイトル・URL・見出し・栄養成分行を機械的に選び、同じコマンドの --index-query を --index-result に変えて標準入力から渡した。Windows単独の検索成功に含めない。入力元の真正性はコマンドだけでは保証できない。公式ページとの別途照合が必要で、この入力経路は固定のTEST試料のみで使用可能。LIVEには接続しない。

公式ページと照合後に限り、対象商品の同コマンドで --record-test を使う。固有の試験ID、合成日付2096年6月23日と24日、集計日空欄、修正保護あり。再実行時は作成済みの同一IDを照合し書換えない。既存試験の合計や同期を変更しない。2食目は再検索禁止で実Meal Logから当該試験の1行を取得、履歴採用が1件であることとNotion数式の値を検証。別名の類似商品は登録せず不採用を検査する。

|公式ページ|初回の4値（kcal / P / F / C）|半量の読戻し|初見の取得経路|
|---|---|---|---|
|[松屋 牛めし 並盛](https://www.matsuyafoods.co.jp/matsuya/menu/gyumeshi/gyumeshi_hp_261013.html)|670 / 18.8 / 27.2 / 85.9|335 / 9.4 / 13.6 / 42.95|19時26分46秒、Windows検索1回と公式GET1回。候補一覧を除外し商品詳細を確認|
|[セブン‐イレブン 手巻おにぎり ツナマヨネーズ](https://www.sej.co.jp/products/a/item/040313/)|258 / 5.2 / 10.6 / 36.5|129 / 2.6 / 5.3 / 18.25|19時26分54秒、公開検索の補助1回。Windowsの直接取得は403。掲載地域は北海道。別地域や旧記事への一般化は不可|

両方とも半量の追加検索0回、似た商品への流用なし。検索・新規書込みを禁止した再読込も一致。実写真の識別精度は未検証。開発時の失敗を含む検索試験は、松屋が有料リクエスト1回とWindows無料検索3回（うち候補重複2回）、おにぎりが有料1回とWindows無料1回と補助検索1回。補助検索の同一応答をBOM対応後に再解析した。調査・独立した出典照合は別集計。

#### 有料試験の留保

[検索仕様](https://developers.openai.com/api/docs/guides/tools-web-search)と[単価](https://developers.openai.com/api/docs/pricing)を照合。試験ではResponsesの上限1ツール、1検索0.01 USD、検索コンテキスト128kに8,192入力分と2,048出力分を確保し、1回9.45472円を先に予約。試験累計30円は月500円の内数。19時21分のおにぎりは検索1件・出典なし。入力4,812、出力91で保守換算2.26244円。松屋は応答の使用量・回数検査で停止。異常時の内訳を保存できず、実額と検索アクション数は不明。9.45472円を未精算のまま保持。組織利用量の照会は権限不足。合計11.71716円は台帳上の確保額で請求額ではない。請求突合前の再送、予約解除は禁止。再開前に異常応答の使用量とツール件数を検査前に保全すること。標準の推奨試算では有料検索0回。

### Meal Log の履歴と実サイト検索

通常の写真入口で、料理識別後、明細の保存前に `history.py` が判定する。追加の入力、承認、店舗の事前登録は不要。自炊は従来の本人マスターを使用。市販品・外食では今回のラベルを栄養素ごとに優先する。ブランド・料理名・規格・国・版・単位・調理状態が合い、取込台帳で作成完了を確認できる採用・暫定行の表示値と公式値だけを再利用する。Meal Log は料理名と規格で絞って食事日時の新しい順に最大20件を読む。公式値は許可ホストも確認。再利用期間は初回の確認日から7日未満とし、再利用のたびに延長しない。改訂疑いが出たら同じブランド・国・商品・規格の旧履歴を無効化。版が裏付けられない商品は検索後も暫定となる。

既存の「分量」に今回の量・割合・基準量、「基準」4列にその量当たりの値、「根拠」に栄養素別の出所を記録。公式情報は「出典URL」「確認日」に残す。「取込情報」の末尾に pfc1 と商品照合用のハッシュ、基準量、変更検出用ハッシュを付加する。過去の倍率、数式の結果、修正値は読替計算に使用しない。例として100g当たり200kcalを150g食べた場合は300kcal。旧行では同じモードの精算済み観測・当初の明細と一致し分母を確認できる場合だけ、メモリ上で基準量を復元する。旧行の更新・新規列・新規DBは不要。推定値は別の食事の根拠にしない。

`catalog_search` は既定 false。将来利用する際は対象設定で true とし、`official_hosts` の許可リストに利用するホストを追加する。通常の OFF では動かない。写真に商品コードがありブランドが欠けるときは、context が有効なら既存の店舗照合と一意な公開カタログ、確定した決済時刻の一致で候補を補う。決済や位置だけでは採用しない。AI再呼出なし。印字された版・コードを照合できない場合、品名だけで置換しない。

|許可ホスト|実検索する公開情報|照合条件|
|---|---|---|
|www.mcdonalds.co.jp|[公式栄養一覧](https://www.mcdonalds.co.jp/quality/allergy_Nutrition/nutrient/) 1 GET|国内バーガー単品、1個または1食、完全名と一意の行、栄養列の順序・単位を確認。セットや追加具材を除く|
|www.nissin.com|[公式カップヌードル一覧](https://www.nissin.com/jp/product/brands/cupnoodle/) と該当商品詳細、最大2 GET|名称と乾燥規格が一致し、食数または調理前gが明示された場合。箱・個から食数を推測しない|

無料カタログの検索は1画像1回まで。固定HTTPSの一覧をWindowsで検索し、日清の詳細は一覧の数値IDで取得する。クエリ、リダイレクト、鍵、画像、座標、決済内容、識別子を送らない。接続先には通常のHTTP接続情報と取得ページが分かる。対象外メーカー、曖昧な規格、表示との矛盾、HTML変更や通信失敗では利用できる今回の表示や検証済み履歴を残し、不足分は推定。空振りは同じ条件で24時間抑制する。部分表示と公式値の衝突時は表示が変われば再照合できる。このカタログ機能に課金型検索APIは含まない。

既存 Journal の state に取得前に上限・予約0マイクロ円の catalog-action を排他記録。定額0円の公開GETに限定する。画像等の costs に未精算・不整合、停止フラグ、当月枠上限、試験累計上限に達した場合は新規取得を見送る。試験累計30円はJST月500円の内数。既存の有料APIの固定台帳・料金期限・予約・精算条件は変更しない。停止は catalog_search=false、全停止は mode=OFF。既存スナップショット、明細、台帳を消さない。切戻しはこの差分を戻すだけでスキーマ変更不要。

#### 公開商品だけでの実地確認

既存の検証台帳と隣接する設定を使う。environment=test、mode=OFF または SHADOW、paid=false、trial=true。次の明示コマンドに限りプロセス内で上記2ホストを許可。公開商品名を直接入力し、既存台帳の public-trial 名前空間で初見・別食の半量・別規格を検査する。通常の写真経路と共通の Products を通し、Meal Log の代わりに台帳内の隔離行を保存・再読込する。実Notion・Dropbox・AIに接続しない。

```powershell
python pfc/job.py public-search --config $settings --sample burger
python pfc/job.py public-search --config $settings --sample noodles
```

2026-12-20 19時02分 JST 実測。数値は kcal、P、F、C の順で、日次丸め前。

|公式商品・基準|初見1検索|半量、履歴1件・追加検索0|別規格1検索、流用なし|
|---|---|---|---|
|[ビッグマック](https://www.mcdonalds.co.jp/products/1210/) 1個|525 / 26.1 / 28.1 / 41.9|262.5 / 13.05 / 14.05 / 20.95|セット|
|[カップヌードル](https://www.nissin.com/jp/product/items/13462/) 78g 1食|364 / 10.7 / 15.6 / 45.1|182 / 5.35 / 7.8 / 22.55|100g|

各回0円。商品ごとに初見を作り直した19時05分の再検証では同じ4値、半量0検索、別規格は不一致記録により0検索。19時00分の予備検証を含む実装経路の合計は8検索・11 GET。調査時の個別ページ閲覧とは別集計。台帳にURL・取得時刻・SHA-256・採否を記録した。栄養一覧のSHA-256は `7cf52213e2cb6a17d89e21cd33d0d5d606e5f040c9bc89df765e44f53e0e296a`、日清商品詳細は `38c23d2e2c5c7660be0992444bf99ffaba645cda2f6fe28b0a74f7bb945b7889`。実写真での識別精度や実Notion経由の履歴再利用は未測定。

1. 承認後の切替は試験と異なる2DB、environment=production、LIVE、新しい開始日を使用。正しい Health が見えなければ停止。Windows 台帳の識別情報が変わる移設・設定変更では勝手に再初期化しない。既存 iPhone 自動保存先と外部送信可否も先に確認する。
2. Widget は Health Worker に PFC_READ_TOKEN（別の32文字以上のランダム値）と PFC_LOG_SOURCE（Meal Log のデータソースID）を設定。Scriptable の Keychain に mealOrigin と mealRead を保管し Scriptable.js を利用。GET /api/meal-pfc/today は JST 5時境界で最新の確定同期スナップショットだけを返す。目標なし。100行超、更新途中、件数・時刻不整合では確認中。表示から AI を呼ばない。

## 店舗候補の照合（既定 OFF）

店舗候補の注記は Windows の写真処理と日次集計の後に動く。上記の商品識別補助は明細の保存前に行う。日記の生成完了を待たない。変更は自分の台帳に登録済みの Meal Log の空の「理由」か、同処理が書いたままの「理由」に限る。例は「購入店候補 サンプルマート（料理一致・通知のみ） / 飲食場所は未特定」。料理、倍率、4値、栄養素別の根拠、取込情報、本人メモは変更しない。家族分・複数人会計・購入金額から摂取分を割り出さない。同じ会計に複数の食事写真があっても料理は写真ごと。写真なしでは明細も参照処理も発生しない。

次は架空の設定例。Git外の設定で context.enabled=true にすると店舗候補を表示し、location=true の場合だけ撮影GPSと位置を併用する。shops は公開情報を確認した店・支店・料理のリスト。自宅・勤務先や私的な別名は入れない。公式の支店ページと栄養ページは別物。店舗候補を追加するためにDBやタスクを新設しない。

```json
{
  "context": {
    "enabled": false,
    "location": false,
    "shops": [{
      "brand":"サンプルマート","branch":"青店","aliases":["ＳＭ青"],
      "items":["弁当"],"sizes":["150g"],"variable":false,"multi_floor":false,
      "lat":0.5,"lng":-120.0,"url":"https://example.org/shop","checked":"2025-01-01"
    }],
    "sources": {
      "expenses":{"database":"<DB>","data_source":"<DS>"},
      "locations":{"database":"<DB>","data_source":"<DS>"},
      "stays":{"database":"<DB>","data_source":"<DS>"},
      "bases":{"database":"<DB>","data_source":"<DS>"},
      "daily":{"database":"<DB>","data_source":"<DS>"}
    }
  }
}
```

- LIVE のみ、既存 Notion 接続で設定したデータソースの親DBと列型を検査。context_source.py はメタデータGETと列限定の query だけ。支出は Merchant、Date、Received At、Status、FamilyCard、Source を使用。金額、通貨、メール、カード詳細を要求しない。位置ログは前後15分、滞在は撮影時点を含むもの。基地の照合には Base Places の座標、半径と分類だけを使用。元の位置・滞在がない場合だけ Daily Log の Target Date から location-facts-v2 の main_sessions を補助利用する。日記、要約、予定、再掲された支出を入力にしない。欠損時にも写真の登録は継続。1回の処理で補助DB取得は24リクエストまで、各照会は最大3ページで欠けた集合を採点しない。
- SHADOW は実参照先に接続しない。模擬実行の test_evidence と、許可済み試料の test_by_image（Dropbox content_hash をキーにした試験用入力）を分離。構造は context_rehearsal.py の架空例を参照。どちらも試験用だけに限定。本番の支出や位置情報を複製しない。SHADOW は単発試験の保存応答または完全一致、LIVE は本人登録の完全一致・LIVE専用キャッシュ・明示許可後の新着解析が対象。
- まず写真だけで料理とブランドを識別。全半角・かな・長音・空白・英字を正規化し、決済端末の短縮名は登録済み別名だけを使う。料理と業態が合わない、写真のブランドと矛盾する、同一ビルで候補が拮抗する場合は結び付けない。候補間の点差が0.16未満なら不明。点数は説明用の順位で確率ではない。
- 決済は前後90分を実時刻で比較する。午前5時や暦日をまたいでも同様。確定は最大1、Pendingは最大0.45、時間差60分で半減。日付だけから時刻を推定しない。通知のみは最大0.24。家族カード、取消、返金、チャージ、重複は除き、複数通知は最も強い1件のみ。写真のブランド一致は1.6。位置は距離75mで半減し、測位精度、撮影時刻との差、滞在時間、記録数を反映。受信時刻しかなければ支出・位置の重みは0.2倍。自宅・職場等の基準点付近や移動中、複数フロアでは距離による支店絞り込みを抑制。自宅の写真でも自炊とは限らない。
- GPSと精度は画像洗浄前に端末内で抽出。照合用に保存するのは店舗に対する粗い近接区分と写真の料理・ブランド等。元画像、精密座標、取引、場所ラベルを照合結果に残さない。撮影から48時間の候補だけを次の既存実行で再照合。通常取得で取消や家族分が判明すれば自動候補を撤回。取得失敗時は既存候補を維持し、新規は支出だけに縮小。本人修正や保護を直前にも確認して停止する。Notion の同時編集には完全な排他保証がない。
- 旧 official.py の店舗キーワード検索はモックのみ。写真と店名、支店、料理、規格が一致し、許可した公開カタログの4項目だけで検索できるときに限定。位置、時刻、金額、ID、URLを検索語に含めない。店のURL、表示の出典、単位、基準量を検証する。量り売り・カスタムや材料説明だけでは採用しない。実課金には別途上限保証と承認が必要。店舗候補だけでマスターや栄養値を変更しない。
- 停止は context.enabled=false。再照合のために台帳を削除しない。自動候補を取り消す場合は現在の理由と記録を照合して該当箇所だけを戻す。本人の編集に一致しない変更を加えない。

### 同じ模擬応答での比較

`python pfc/job.py compare-context` と `python -m unittest discover -s pfc -p test_context.py` を実行。合成7例のうち購入店の正解がある5例でブランド候補を採点。支店の正解率や実写真の精度は未測定。支出の偶然の一致による誤候補も含む。

|入力|正しい候補|誤候補|不明|採点外|誤確定|追加費用|
|---|---:|---:|---:|---:|---:|---:|
|写真|1|0|4|2|0|0円|
|写真＋出費|2|1|2|2|0|0円|
|写真＋出費＋位置|3|1|1|2|0|0円|

店舗は候補としてのみ提示し、確定処理は行わない。栄養の正解がある合成3例の平均絶対誤差は全条件で 8.33 kcal、P 1.00 g、F 0.67 g、C 0.33 g。店舗候補の改善から栄養精度の改善は確認できない。有料検索0回。

### 店舗候補を計算に利用する比較

従来の compare-context は候補表示だけを比較するため、計算は3条件で共通。誤候補は unrelated_payment で、別の買い物の決済が料理の業態に合っていた。新しい `python pfc/job.py compare-products` では独立担当が変更前に固定した holdouts.py の合成10例を使う。入力と正解を分け、全条件の予測後に正解を参照する。公式情報照合だけが比較用の値を変えられる。

|条件|店舗 正／誤／不明|支店 正／誤／不明|改善／悪化／不変|平均絶対誤差 kcal／P／F／C（g）|
|---|---|---|---|---|
|写真|0／0／8|0／0／7|0／0／7|32.29／1.93／1.00／4.70|
|写真＋出費|5／1／2|0／0／7|0／0／7|32.29／1.93／1.00／4.70|
|写真＋出費＋位置|5／1／2|5／1／1|0／0／7|32.29／1.93／1.00／4.70|
|上記＋公式マスター照合|5／1／2|5／1／1|1／0／6|24.29／1.47／0.77／3.79|

全条件とも追加AI・検索費0円、誤上書き0件。店舗2例、支店と栄養は各3例を正解不明で除外。1項目でも悪くなれば悪化と数える。harbour の1例だけが改善。wrong_shop は別規格のため採用せず、未登録の短縮名 no_catalog は不明のまま。実写真精度への外挿はできない。

- SHADOW では context.enabled=true の場合、写真単独の4値とマスター・表示による比較値、採否と理由をローカルに分離保存する。`python pfc/job.py shadow-result --config $settings --image-id $imageId` で表示。本人修正、支払取消、同名の複数ブランド、取り分不明、量り売り、共同会計、表示との矛盾は不採用。店名だけでは置換しない。本人登録値とラベルを優先し、名・規格・分量・国・版・基準量を一致させる。比較による本番値・TESTの栄養値の更新はない。
- shops が空でも有効な公式マスターのブランドと商品名から候補を抽出できる。短縮名や支店を勝手に補完しない。未知の店舗でも写真単独処理は続く。
- 公開ページの取得は既定OFF。この固定JSON機能は一般検索を使わない。費用0円が保証された事前検証済みの公開JSONを1件だけ、管理者が承認した場合に限り mode=OFF の独立した設定で `python pfc/job.py import-public-page --config $offline` を実行できる。official_hosts と context.official_pages_enabled=true、context.public_pages に url、checked、sha256（検証済み本文）、free=true を指定。HTTPS固定URLへクエリ・認証・リダイレクトなしでGETし、64KiB以内でハッシュと栄養列を検証。type=nutrition、fixed_portion=true、brand、name、spec、country、version、unit、stage、basis、栄養値のある文書だけを対象とする。対応する同じ設定で登録済みデータを再利用する。この固定JSON機能は画像起点のネットワーク呼出0回で、実ページ未検証。上記の公式カタログ検索とは独立している。

## 料金と監視

[モデル](https://developers.openai.com/api/docs/models/gpt-5.6-luna)、[料金](https://developers.openai.com/api/docs/pricing)、[画像](https://developers.openai.com/api/docs/guides/images-vision)、[検索](https://developers.openai.com/api/docs/guides/tools-web-search) を 2026-12-20 に照合。推奨は GPT-5.6 Luna 標準、1画像1回、再読取・自動検索なし。画像の課金上限算定に公開パッチ倍率を使えるモデルを選択。1024角以内に縮小し最大1024パッチ × 1.2 を切上げて1229入力トークン。画像以外は固定指示とスキーマだけ。8192入力、2048出力で先に予約し、実際の usage で保守的に精算する。価格・為替は設定値で、標準プラン以外や外貨の実請求額を保証するものではない。モデル変更は単価・上限の再検証と許可リスト更新が必要。30日で価格承認が失効する。適用単価の上昇、換算レート、税・手数料が余裕を超える前に設定を更新する。

|仮定|費用|
|---|---|
|入力 $0.20/百万、全量を1.25倍の書込単価で計上。USD換算160円、さらに25%余裕|画像1229で0.06145円、テキスト1271で0.06355円|
|出力 $1.20/百万、600トークン|0.144円|
|検索アクション・検索内容・再読取・有料再試行・追加インフラ契約|各0円。ツール自体を渡さない。既存枠内を想定|
|マスター50%、検索0%、全写真で識別1回の保守的概算|1枚0.269円、90枚24.21円、150枚40.35円|
|1回最大予約|0.90112円。月500円、初回試験累計30円は引下げのみ|

status の months は JST 月、予約行数、精算済み・未精算の各マイクロ円。精算済みは usage に安全余裕を入れた換算額で、請求書の実費とは区別する。費用表の障害時は不明を0にせず、保存可能な未処理IDと無課金の完全一致だけ継続。台帳全体の破損時は処理を止めて復旧する。SQLite は事前予約・費用・解析結果・水位を保存する。画像の BLOB は登録まで。未精算を自動再送せず、月末3分は新規予約を止める。前月受信分は通常の朝実行を含む26時間までの初回のみ、過去の予算保留は繰り越さない。料金不備・上限時も確定済みや完全一致は無課金。保留行の確認は必須承認フローではない。API 429は次回に読み直し、応答不明の POST は ID 再照合で見つからなければ保留。ページ作成の応答不明、未精算、重複日、差異は自動でリセットしない。単一PC、単一台帳が前提。別PC実行、Notion同時編集、送信直後の障害には分散トランザクション保証がない。

## 切戻し

切替前に旧版・各設定・DBスキーマと対象日4値・保護されたローカル台帳を保全。失敗時は PFC だけを OFF にし、既存タスクを止めない。日記と Health の設定・旧 Worker・Windows コードを揃えて戻す。独立コピーで git apply -R --check に続き -R を3差分に対して実行し、新規ファイルを含め旧版との一致を確認する。台帳を消さず、現在値と当処理の最終値が一致する日だけ個別復旧を検討する。過去一括解析、旧数値の一括上書き、メール再送は禁止。
