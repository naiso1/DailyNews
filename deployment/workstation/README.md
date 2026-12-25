# Processing workstation

The production web server stays on IEWEB01. Only collection/AI/publishing move
to DESKTOP-97FRPLP, under the Owner account.

## Runtime and schedule

Both editions default to Copilot for the Japanese news headline and summary.
The collector uses the image worker's dedicated account and browser lock.
If the worker is busy, unavailable, or returns an unusable answer, the article
uses the existing local LLM path. The collection log records the first-pass
provider and fallback reason. For a local-only run set
`DAILYNEWS_SUMMARY_PROVIDER=local`. Relevance scoring still uses the local model.

- Repository: `C:\Users\Owner\Desktop\DailyNews`
- Python: `%LOCALAPPDATA%\DailyNewsRuntime\venv\Scripts\pythonw.exe`
- Action: `-B C:\Users\Owner\Desktop\DailyNews\deployment\workstation\run.py`
- Weekdays at 00:00 JST. Task: `DailyNews_RunSearchAndUpdate`.
- Owner must remain signed in. Locking the screen is OK; signing out is not.
  After a reboot, sign in as Owner. This is not a logged-off service.
- `DailyNews_ResumeAfterSignIn` checks two minutes after sign-in and every 30
  minutes while signed in. It uses `run.py --recover-if-needed`, the same process
  lock, weekday/holiday policy and saved model settings. It skips an active run
  and verifies published article/insight data before skipping completed editions.
  Recovery is limited to two attempts per edition/JST day; it never directly
  sends mail or opens a sign-in dialog. Install with `install-recovery.ps1`.
  A surviving collector/updater child also blocks recovery. The recovery task
  allows 12 hours. The installer tries to extend the nightly task's 7-hour limit
  too; if that protected task denies the change, it is left intact and a warning
  is logged. Recovery never treats a surviving child as a failed, stopped run.
  A reboot still requires Windows sign-in, and expired exaBase authentication
  may require the user's identity verification. No password is saved for auto-login.
- Overlapping invocations are rejected by Task Scheduler and a process lock.
- `processing_host.json` selects the sole active processing host. The scheduled
  runner checks this before log/status writes, network requests or subprocesses.
  On other hosts it exits without collecting, publishing or touching mail status.
  Missing/malformed policy fails closed. `run_search_and_update.py
  --check-processing-host` prints the decision and exits without running a pipeline.
- Model comes from the private `llmModel` setting; context 8192, parallel 1.
  Optional `gpuOffload` controls the GPU layer ratio (for example `0.7`),
  leaving room for context and vision on a 16 GiB GPU. No value means automatic.
  The launcher starts LM Studio's
  daemon; the collector prepares the requested model without overlapping loads.
- Exterior collection keeps a maximum of 30 AI-reviewed candidates per region
  (20 for papers) and 10 rotating search keywords. Since 2026-11-02, candidates
  with exterior/trend clues are reviewed before weak feed matches, newest first
  within each group and within the existing seven-day window. Dates do not get
  equal quotas. Clues only prioritize review; they never approve publication.
  One structured text assessment now supplies relevance, category and score,
  replacing the separate binary gate and repeated photo/score requests. Images
  do not decide admission; their URLs are retained, while omitting vision input
  leaves more context for source facts. Grounded market/design reports qualify without
  component engineering details. Only accepted candidates are summarized;
  failed assessments cannot reuse an old target verdict. Source-date thresholds,
  duplicate checks, exclusions and the 10-per-region publication target remain.
- No post-run sleep. Sleep is inhibited during the process only.
- Since 2026-11-10, both editions prioritize Copilot and use exaBase for missing
  images when Copilot is unavailable. Uncertain submissions are held for review;
  paid image APIs are never used in Copilot mode. Existing images remain, and
  text publication continues when an image is unavailable.
  See [Copilot operations and rollback](copilot/README.md).
- Since 2026-11-02, the existing recovery task also resumes missing images in
  today's successfully published issue after browser-provider authentication returns.
  It uses a private image-only journal, retains completed images, and retries a
  failed deployment without generating again. No mail or API fallback is used.
  See [image recovery](exabase/README.md#認証復帰後の画像補完2026-11-02).
- OneDrive starts in Owner's session. Existing Power Automate weekday 08:00
  success/failure delivery and mailing-list management stay unchanged.
- Before daily delivery, `DailyNews_ExteriorMailingListSync` runs at 07:50 on
  weekdays (with missed-start recovery). The former two-minute repetition was
  removed on 2026-11-04. The same enrollment/export runs during news updates and
  explicit manual mail preparation. It reads the latest dated employee CSV,
  enrolls missing interior/exterior room members in their own edition, and keeps
  existing disabled subscriptions and previously imported/deleted recipients.
  No login account, administrator permission or weekly-mail recipient is created.
  See [mail operations](../notifications/README.md) for checks and rollback.
- `DailyNews_ExaBaseSessionMaintenance` checks and refreshes exaBase authentication
  at :10 and :40 while the user is signed in and the workstation is awake. It skips
  while the news pipeline holds `run.lock` and does not generate images or send mail.
  See [exaBase authentication maintenance](exabase/README.md#30分ごとの認証確認).

## Private configuration

For a one-time model comparison, use `run.py --llm-model MODEL` and optionally
`--gpu-offload RATIO`. These apply only to that process and its two edition
children; `workstation.json` and the next scheduled run remain unchanged.
An explicit model also overrides the department idea-generation/review model
through `DAILYNEWS_IDEA_MODEL`, avoiding a second model being loaded mid-run.

`%LOCALAPPDATA%\DailyNewsRuntime\workstation.json` contains `hostname`,
`repository`, `oneDriveAccount`, boolean `enabled`, optional `llmModel` and
`gpuOffload`. Without a model override the fallback remains Qwen3.5 9B.
Qwen3.8-27B also needs its matching mmproj GGUF for image input; validate both
text and vision after any model change. The configuration contains no API key.
The Gemini API key comes from Owner's User environment. Proxy settings apply
only to the launcher and its children; other applications are not reconfigured.

`run.py --check-only` verifies SSH, a read-only recipient export, server health,
native LM Studio model state and a GitHub push dry run. It does NOT collect,
generate images, publish content/status, change the mailing list or send mail.
It records `%LOCALAPPDATA%\DailyNewsRuntime\preflight-result.json`.

Logs: `%LOCALAPPDATA%\DailyNewsRuntime\logs` plus the repository's collection
`logs` folder. Check the dated status as well as exit codes. One passed smoke
test does not guarantee every future article will translate successfully.

## Rollback

Disable the NEW task first and wait for any running pipeline to stop safely.
Set the new private configuration's `enabled` to false. Bring the OLD
repository up to date (including generated content and status) before enabling
its processing again. Change `processing_host.json` to the OLD hostname on both
copies only after NEW is stopped. The OLD task may still be enabled in Windows
when its protected task settings cannot be edited; the host policy then makes
it a no-op. Do not describe this as a disabled Windows task. Keep the original machine and
migration archives until the first scheduled production run has been verified.

Do not run `google_search_script.py --help` for inspection: it has historical
top-level collection side effects. Use AST-based tests instead.
## 内装版のニュースと技術報告書を組み合わせた企画

2026-12-08掲載日以降が対象。12月25日の改修後は内装版の各地域で最大3記事を候補とし、2案ずつを目指す。公式RAGの該当ページから一般化した着眼点と記事をCopilotに渡す。作成できないときはローカルモデルで補う。原文との整合、企画の仕組みと比較方法への反映をローカルで点検する。直近2号または当号で使用済みの出典キーは使わない。報告書を使う企画処理の累計が20分に達したら新しい検索は開始せず、残りは通常の企画生成に回す。ログの `[REPORT_IDEA]` で接続、PDF照合エラー、作成元、採否を確認できる。

当号の先に採用した案と、内装は過去30日、外装は直近5号の全地域から、課題や仕組みが近い過去案を抽出する。記事の事実や車名を除いて提案内容を比較し、課題と実現方法が重なった案は再考する。

無人検索には発行担当のWindowsアカウントで `node deployment/workstation/report-ideas.cjs --login` を実行し、専用Edgeで公式BOTにサインインする。`--check` は質問を送らず本人接続を確認する。個人用のCopilotの接続とは独立している。未接続時はページを確認済みの知見を参照する。適合する根拠がなければ通常の企画生成を続ける。

ワークステーションの `%LOCALAPPDATA%\DailyNewsRuntime\report-ideas` に担当者設定、確認済みの知見と検索記録を保存する。PDF照合は日次実行用Pythonの `pypdf` と、文字化け時の `pypdfium2`（検証版5.14.0）を利用する。同フォルダーの `pdf-lib` と `pdfium-lib` にもそれぞれ配置できる。新しい資料は、公式引用で開いたPDFページに根拠の原文が存在し、その内容をローカルモデルで点検できたときだけ使う。Gitと画像生成に渡すのは一般化した着眼点から作った企画。報告書の出典と方法説明は内装版サーバーの認証付き経路で表示する。
