# 毎朝3時の食事記録を別のWindows PCに復元する

このディレクトリはローカルCodex版の復旧用ソース。毎日03:00 JSTにCodexが新着写真を解釈し、プログラムがMeal Log、Health condition、日記Worker経由のDaily Logを同期する。別途課金の画像解析・検索ジョブは起動しない。新着の写真はDropboxの非公開リンクで表示し、日記生成は独立して維持する。GitHubへのpushでは端末の自動化は登録されない。

## 復元できる範囲

- この版のコミットを指定してリポジトリ全体を取得する。必要な画像処理コード2本と依存版は隣の pfc から復元する。
- 写真は元のDropbox、明細とマスターは元のNotionにあることが前提。新しいDBを作らない。Windowsの認証情報、個人のDB・ビューID、Workerの実URL、実行履歴、写真、ローカル台帳はGitに入れない。PCを交換したらDropbox・Notionに再接続し、日記の資格情報は新しいWindowsユーザーで再設定する。
- 復旧前に旧PCの定時処理が同時に動かないことを確認する。2台での同時実行は想定しない。日記Worker、正午の日記生成の復旧はそれぞれ別途確認する。日記本文の再生成やメール再送は行わない。

## 1　設定を復元

WindowsのローカルCodex、PowerShell、Python 3.13を用意。システムの時刻を日本標準時に合わせる。リポジトリ直下で次を実行する。設定と展開先は、アクセスを本人に限定したGit管理外のローカル領域にする。

~~~powershell
$inputFile = Join-Path $env:LOCALAPPDATA 'MealCodex.settings.json'
$dest = Join-Path $env:LOCALAPPDATA 'MealCodex'
if (Test-Path $inputFile) { throw '既存の設定を確認してください' }
Copy-Item -LiteralPath .\pfc-codex\settings.example.json -Destination $inputFile
~~~

Codexが既存Notionを読取専用で照合し、設定ファイルをローカルに記入する。テンプレートには値を入れない。IDはハイフン有無どちらも可。類似名、TEST、複数候補は自動選択しない。

| 項目 | 確認先 |
| --- | --- |
| page | 本番の「食事写真・PFC記録」親ページ |
| log_db / log / log_view | 本番 Meal Log のDB、データソース、取込管理ビュー。集計日降順、絞り込みなし |
| master_db / master / master_view | 本番 Meal Master のDB、データソース、定番料理ビュー。絞り込みなし |
| health_parent / health_db / health | Health conditionの親、DB、データソース。Dateと数値4列を確認 |
| daily_db / daily | 日記側の設定と一致するDaily LogのDB、データソース。Target Date、Date、数値4列とMeal summaryを確認 |
| diary_origin | 管理者が管理している既存の日記WorkerのHTTPSオリジンのみ。パス・資格情報なし。第三者のURLを設定しない |
| first_day | 元の運用開始日を引継ぎまたは最初の管理対象の集計日と照合。YYYY-MM-DD |
| resume_at | 新着を再開する受信日時。YYYY-MM-DDTHH:mm:ss+09:00。最終成功以降の空白を照合し、無断で過去分を再処理しない |

## 2　新規ディレクトリに展開

~~~powershell
py -3.13 .\pfc-codex\restore.py $inputFile $dest
if ($LASTEXITCODE) { throw '復元に失敗しました' }
py -3.13 -m venv "$dest\env"
if ($LASTEXITCODE) { throw '仮想環境を作成できませんでした' }
& "$dest\env\Scripts\python.exe" -m pip install -r "$dest\lib\requirements.txt"
if ($LASTEXITCODE) { throw '依存パッケージを確認してください' }
Push-Location $dest
try { & '.\env\Scripts\python.exe' -B -m unittest test_diary_sync } finally { Pop-Location }
~~~

初回コマンドが表示するマニフェストのSHA-256を復旧記録に残す。既存の展開先は上書きできない。稼働中のファイルを直接更新しない。

旧PCの保護された、同じ本番用の progress.json と diary-state.json が両方ある場合は上の restore.py 実行時に --backup とそのディレクトリを付ける。保存済みの開始・最終時刻が優先される。未完了の書き込みは要照合。秘密や台帳をGitHubへ送らない。

## 3　認証と無課金検査

CodexのDropboxは年別食事フォルダーの読取、Notionは本番Meal Logの読書きとMasterの読取が必要。日記連携には既存のNotion統合と日記Workerの認証を使う。Windows資格情報の暗号化はPC・ユーザーに依存する。古い暗号ファイルを他のPCで使い回さない。同一端末・同一ユーザーで既にある正しいSecureStringを使用するか、新PCで次を本人が実行する。秘密はチャットやコマンド引数に書かない。

~~~powershell
foreach ($name in @('NOTION_TOKEN','WORKERS_BEARER_TOKEN')) {
    $path = Join-Path "$dest\secrets" "$name.clixml"
    if (Test-Path $path) { throw '既存の秘密ファイルがあります' }
    Read-Host $name -AsSecureString | Export-Clixml -LiteralPath $path -NoClobber
}
~~~

復元した RUNBOOK.md の検証コードをCodexで使う。初期状態は停止。検査時は末尾の scan を次の順に置き換える。認証失敗、型、接続先の矛盾があれば中断する。

1. test と rehearse で合成データ、重複、中断復旧、訂正と除外を確認。
2. verify で実際の親、DB、表示設定を読取確認。Dropboxで対象年のフォルダーも確認する。
3. 旧台帳がない場合、recover で既存Meal Logの全ページから完了済み写真のIDをローカルに復元する。欠損・重複・未完了で停止する。元データを再解析しない。明細のない非食品や除外済み写真の処理履歴は復元できない。以前の最終成功時刻が不明なら、再開時刻より前の空白は別に確認する。
4. plan で直近の差分を読取確認する。旧台帳がなく既存値と競合する場合のみ、以前の自動同期によるものと確認した直近の集計日を指定して await eval(load("mealRunner"))("adopt", 日付文字列の配列) を実行できる。31日前までの管理対象に限定する。4値と要約を照合し、合致した分だけローカルの所有記録を再構築する。手入力の日付は含めない。再度 plan で確認する。明細のない日は日記の照合対象にならない。
5. 旧記録の照合が終わってから有効化する。実際の初回は写真枚数と4値、日記要約、重複なしを確認する。

## 4　定時運転と停止

有効化時のみ PowerShell で New-Item -ItemType File -Path "$dest\enabled" を実行。Codexの既存登録名「毎朝3時の食事写真・PFC記録」を照合して同じ登録を更新する。移行時に存在しなければローカルの同一スレッドの定期実行を1件作成する。毎日03:00 JST。次の指示に復元先と手順書のハッシュを指定する。ハッシュは Get-FileHash "$dest\RUNBOOK.md" で取得する。

> 毎日午前3時（日本時間）にこのPCのCodexで食事写真を記録する。指定した絶対パスのRUNBOOK.mdのSHA-256が登録値と一致することを確認してから、検証済みコードでscan、写真判定、finishを実行。新着ゼロでもfinishを実行。書き込みは本番Meal LogとプログラムによるHealth condition・日記の栄養同期と日記の食事写真リンクへの追記に限る。新着の写真はDropbox非公開リンクのみ。旧添付は保全し新規アップロード禁止。本人訂正を保護する。手動転記、別途課金のAI、検索、日記本文、メール、公開、TEST、タスク変更は禁止。件数、日別4値、保留、日記照合結果だけを報告。異常時は台帳を保全して停止。

登録後は同じIDが有効で次回時刻が正しいことを読み戻す。Windowsの既存タスクは変更しない。停止時はCodexの登録を一時停止し、実行中でないことを確認して enabled を無効な名前に変更する。復旧は検証済みの旧展開先・プロンプトに戻す。台帳を消さない。切替後の入力がある場合は最新の進捗と同期記録を照合してから再開する。

## 任意の並行比較

通常の復旧では無効。比較に同意がある端末だけで、既存の scan と finish の間に parallel.js を挟む。起動元は同じローカル Codex。比較用の重複したポーリングを作らない。別の本番書込ジョブを有効にしない。比較用の明細や画像は公開しない。

- scan が確認した撮影時刻、受信時刻、内容ハッシュ、縮小画像のハッシュを使う。使用中の自炊マスターはローカルの計算だけに使用。写真ごとの判定を本番側が先に固定し、顔・住所・決済画面などを矩形で隠した上で、比較にも使える場合だけ photo と api_safe を true、masks を矩形の配列にする。category は自炊・外食・市販・間食・飲料・混合・不明から選ぶ。保留・非食品・明らかな重複・送信不可は除く。
- 信頼済みソースのハッシュを照合して読み込んだ parallel.js の関数に、固定の起動コマンド、decisions、通常の finish を実行するコールバックを渡す。比較側の準備に失敗しても finish は1回だけ実施する。比較はメモリ上でマスクした画像を保持し、本番の処理済み台帳を確認してから同じ食事を最大9枚で送信。台帳にない写真は送信しない。完了の応答が不明な場合は台帳を確認し再送しない。比較側はNotion、Dropbox、日記へ接続しない。
- 配備済みの本番と独立した比較用の検証済みGit作業ツリーを使う。既存の共有課金台帳と同じディレクトリの continuous.local.json に enabled、scope（new-food-comparison-v1）、since（許可後のタイムゾーン付き日時）、publish（false固定）、stage_root、pricing、version、monthly_yen（通常上限500）を設定。本人が継続比較に限って上限を解除した場合だけ monthly_yen を外し budget_policy に report-only-new-food-v1、notice_yen に500を指定する。一般LIVEや単発試験の設定は変更しない。既存の旧検索の例外は個別承認がある場合のみ対象予約のID・月・予約マイクロ円を並べた空白なしJSON配列のSHA-256を held_search_sha256 に設定する。予約と実額を混同しない。
- 端末内のマニフェストには config、python、key（ユーザー保護のSecureString）への絶対パス、config_pin と python_pin に各SHA-256、files に空オブジェクトを用意。検証済みコードで pin_compare.ps1 -Manifest <パス> を実行し、出力されたハッシュを起動手順に固定する。外部から受け取ったハッシュをそのまま採用しない。比較用の compare.ps1、parallel.js 自身も起動側で固定。compare.ps1 -Manifest <パス> -Pin <固定値> -Action status で鍵の読取可否と台帳を確認。report は非課金の集計、morning は本番の scan 実行中にだけブリッジから使用。台帳や照合情報の消失時は再初期化しない。
- 週次は report の取得、処理漏れ・重複・品目・分量の原因調査、架空データの回帰テスト、差分レビュー、CI、比較版のみ更新。料金は期限前に再確認。比較版とGPT版の一致は正解率ではない。数値は写真別に比較し、正解0は絶対差のみ。対象外や取得失敗も別に数える。実物の表示・計量・本人確認等の独立した正解が不足する場合は未確認のままにする。十分な日数・件数・種類の独立評価後も本番切替には本人の承認が必要。
- 単体試験はリポジトリ直下で python -m unittest discover -s pfc と npm test。停止時は並行比較と週次改善だけを外し、通常の finish に戻す。課金・処理台帳は巻き戻さない。

## 写真リンクの復旧

本番の親・DB・データソースを照合し、Meal Log に「写真リンク」（URL）、Daily Log に「食事写真リンク」（テキスト）があることを確認する。欠けている列だけ追加し、対象ビューの旧写真欄の横に表示する。既存のファイル列とその値は残す。型が違えば停止。既存の日記用Notion統合は対象日行の読取・更新が必要。Dropbox は読取だけでよく、共有リンク発行権限は不要。旧 Windows の MealPhotos を有効化しない。

復旧後の test / rehearse と test_diary_sync で再送・中断・複数料理・多数枚・手入力保護を確認する。初回の新着で両欄を照合し、閲覧権限のあるDropboxアカウントで開けるか確認する。リンク先は原本のパスに依存する。切戻し時は自動処理を止めて同じ版の手順・コード・登録指示をまとめて復元し、写真や台帳を巻き戻さない。


写真の読取失敗は intake-errors.json に内容ハッシュ・固定理由コード・最終確認時刻・試行回数を保存する。URL、ファイル名、例外本文は保存しない。読めた写真は通常どおり登録し、失敗がある間は取得位置を進めず、完了した写真のハッシュだけを保存する。次回は失敗写真を再試行し、正常写真を二重登録・再課金しない。失敗台帳の読取・保存障害は取込を停止し、既存台帳を初期化しない。
