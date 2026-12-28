# 單一命令 run 與續跑協定（B117-G5B2-RUN-ONLY-R2-261116 起適用）

本文件是 Executor 命令、固定輸出行、續跑與人工處置的唯一說明；提示詞的第五節（production）或第四節（promotion）只複述其中 Executor 需要的部分。程式與測試為準，本文件與其不符時以程式為準並須修正本文件。

## 1. 命令

提示詞只列兩個命令，且兩者都只能以提示詞原文執行：

- `run`：依序執行本批所有尚未完成的步驟（含最後的 timing 與回覆），每個步驟只執行一次，用作業系統檔案鎖防止兩個 run 同時執行。步驟邏輯、紀錄、S1 處理與回覆組裝與逐步命令相同，每一步仍在獨立行程執行。
- `resume-check`：唯讀，只印一行 `RESUME_CHECK STATE=… NEXT=… DONE=… HALTED=… LOCK=…`，不建立或修改任何檔案。

逐步命令（`preflight`、`setup`、`apply` 等）仍存在，只供審查官在人工復原時明確指示使用，Executor 不得自行使用。逐步命令不檢查 run 的鎖，所以 run 執行中不得同時執行任何逐步命令。

## 2. 結果只看固定行，不看 exit code

`RUN_REFUSED` 的 exit code 是 2，與既有 `S1 USAGE` 相同，所以判斷一律以印出的固定行為準：

| 固定行 | 意義 | Executor 動作 |
| --- | --- | --- |
| `RUN_END STATE=COMPLETE TIMING_RC=<rc>` | 所有步驟完成並已呼叫 timing（不含 PASS 字樣，結果以回覆區塊的 `REPLY_SELF_CHECK` 為準） | 依提示詞回覆節回覆，結束 |
| `RUN_STOPPED CODE=RUNNER_UPDATED NEXT=<步驟>` | 本批更新了 runner，正常停點 | 再執行一次相同的 run（只准一次） |
| `RUN_STOPPED STEP=<步驟> RC=<rc>` | 步驟失敗，該步驟已自行印出 S1 與回覆 | 停止，依回覆節回覆 |
| `RUN_STOPPED CODE=GIT_IDLE_CHANGED` 或 `GIT_IDLE_CHECK_FAILED` | 第 5 節的閒置檢查未通過，尚未建立 control，未做任何修改 | 停止並回報，不重跑 |
| 其他任何 `RUN_STOPPED`、`RUN_REFUSED`、`RUN_INTERRUPTED`、`S1` 行 | 需要人處理 | 停止並回報原始輸出，不重跑 |

`RUN_STOPPED STATE=COMPLETE|HALTED … CODE=REPLY_NOT_REPEATED` 表示任務在這次 run 開始時就已結束，回覆（TIMING 或 EXECUTOR_REPLY_UNAVAILABLE）在先前的輸出中，timing 是一次性的，不會再印。

## 3. 續跑（命令中斷時）

只有在命令沒有印出第 2 節任何固定行就結束或被中斷（逾時、斷線、視窗關閉），或已執行約 4 小時仍沒有印出其中任何一行時（IDE 可能把已結束的命令一直顯示為執行中，見第 7 節），Executor 才執行一次 `resume-check`，依 STATE：

| STATE | 意義 | 動作 |
| --- | --- | --- |
| `NOT_STARTED`、`RESUMABLE` | 沒有 run 在執行，下一個步驟尚未開始 | 再執行一次 run（這種情形只准一次） |
| `RUNNING` | 有 run 持有鎖（執行滿約 4 小時的情形，可能是本命令自己仍在執行） | 停止並回報，不得中止該 run |
| `INTERRUPTED` | 下一個步驟已開始卻沒有完成標記，可能已改動工作區或遠端，也可能仍在執行 | 停止並回報，絕不自動重做 |
| `PREVIOUS_STEP_UNCONFIRMED` | 最後一個已完成步驟的紀錄不以 result=0 的完成標記結尾 | 停止並回報 |
| `COMPLETE`、`HALTED` | 任務已結束，回覆應已在先前輸出 | 停止並回報原始輸出；若已擷取的輸出中沒有回覆（IDE 輸出遺失），由 USER 以唯讀方式讀取 `.git/<TASK_ID>-executor-reply.txt`（只在回覆自檢通過後才寫出，不存在表示走了 `EXECUTOR_REPLY_UNAVAILABLE` 備援）貼給審查官，或請審查官人工處置 |
| 其他（`BINDING_DRIFT`、`CONTROL_INCONSISTENT`、`UNKNOWN_LOCK`、`UNAVAILABLE`） | 綁定或紀錄不一致 | 停止並回報 |

## 4. 審查官與 USER 的人工處置注意事項

這些來自第二意見對 run 的觀察（G5-b1 紀錄 O-1 至 O-9），審查官處置如下：

- O-1：Windows 在行程被終止後釋放鎖可能延遲數秒。看到 `RUNNING` 或 `RUN_ALREADY_ACTIVE` 時，人工處置前先等約 30 秒再查一次，不得僅憑第一次的結果就判定另有 run 在執行或沒有。
- O-2：父行程被終止、子步驟仍在執行時，`resume-check` 會報 `INTERRUPTED` 且 `LOCK=FREE`。`INTERRUPTED` 的意義是「步驟已開始、沒有完成標記」，不是「已停止」；任何人工處置前必須先確認沒有 runner 行程存活（Windows 以工作管理員或 `Get-Process` 查 python 行程）。
- O-3：`resume-check` 探測鎖時會短暫取鎖（POSIX 為整檔鎖，Windows 鎖檔案尾端之後的一個位元組），該瞬間同時啟動的 run 會被拒絕，這是安全方向；Executor 看到被拒絕時依第 2 節停止並回報即可。
- O-5：逐步命令不檢查 run 的鎖，所以只有審查官明確指示時才可使用，且須先確認沒有 run 在執行。
- O-8：前景 Ctrl+C 時子步驟比逐步執行更快被強制結束，判定結果仍是 `INTERRUPTED`。
- O-9：模板以固定行判斷，不以 exit code 判斷（第 2 節）。
- O-4：更新 runner 的批次（`runner_update`）在 apply 階段替換 runner 檔，父行程仍是舊版程式，所以 run 在替換 runner 檔的步驟之後以 `RUN_STOPPED CODE=RUNNER_UPDATED` 停止，再執行一次相同的 run 即由新版 runner 續跑；這個停止只在 `runner_update` 為 true 的批次出現，且 runner 檔位元組必須真的改變。
- O-6、O-7：子行程在 UTF-8 模式沒有行為差異；`batch_sim` 的 S1 允許字彙隨 runner 新增常數變寬，不影響判定。

## 5. Git 閒置檢查（原 PRESTART 區塊 C）

宣告 `native_preview` 為 true 的 production，`run` 在第一個步驟之前（任務尚未開始時）取得鎖、印出 `RUN_IDLE_CHECK seconds=210`，等 210 秒後比對工作區所有檔案與目錄（包含 `.git`，不含本任務自己的 `.git/<TASK_ID>-` 檔案）的模式、大小與時間戳記，無變動才印 `GIT_IDLE_OK` 並繼續；有變動印 `GIT_IDLE_CHANGED`、無法讀取印 `GIT_IDLE_CHECK_FAILED`，並以 `RUN_STOPPED CODE=…` 停止（exit code 6），此時尚未建立 control，也沒有任何修改。批次模擬（`HHAI_BATCH_SIM_ROOT` 的模擬工作樹）不等待。已開始的任務（control 已存在）續跑時不再等待。`delivery_pack` 的 PRESTART 不再含區塊 C。

說明（G5-b2 第二意見 O-1 至 O-4）：

- 「不含本任務自己的檔案」只對原地改寫有效；建立或刪除檔案仍會改變 `.git` 目錄本身的時間戳記。run 在 210 秒內不建立任何檔案（鎖檔在快照之前已建立），所以不影響判定。
- 一般 `git status`（會更新 index）、存檔、切換分支或開啟原始檔控制面板，在這 210 秒內都會造成 `GIT_IDLE_CHANGED`（安全方向：停止、未改任何檔）。舊區塊 C 同樣如此，但當時 Executor 尚未啟動；現在檢查發生在 Executor 啟動之後，所以 PRESTART 要求 USER 在 Executor 啟動後約 4 分鐘內不要操作 IDE。
- Windows 上 Python 3.14 的 `st_ctime_ns` 仍是建立時間（官方文件說明未來會改為中繼資料變更時間），只抓得到檔案重建，抓不到純屬性變更；舊區塊 C 相同，沒有放寬。
- UNKNOWN：Antigravity 的原始檔控制整合是否在這段時間自行執行一般 git 命令，待第一個以 run 執行的真實批次觀察。

## 6. 額度

啟動第一個命令之前，若 IDE 顯示額度或權限不足以完成一次命令與回覆，不要啟動，直接回報（此時尚未修改任何檔案）。run 啟動後，額度消耗只剩這一次命令與回覆，不得為省額度而中途停止或另行補救，一律依第 2、3 節處理。

## 7. UNKNOWN 與備援

- UNKNOWN：Antigravity IDE 對長達約兩小時的單一命令的行為（逾時、輸出擷取、是否在 IDE 逾時後殺掉行程）尚未實測（約 9 分鐘的 run 已有一次觀察，見下一項）。備援是第 3 節的 `resume-check` 加再執行一次 `run`：命令被中斷時，若 run 與其子步驟都被終止，`resume-check` 報 `INTERRUPTED`（步驟已開始）或 `RESUMABLE`（在兩個步驟之間）；前者需審查官處置，後者可續跑。審查官在第一個以 run 執行的真實批次完成後，依 Executor 回報的實際行為更新本節。
- 已知的 IDE 問題（第二意見 N-4，Antigravity 論壇）：已結束的命令，`command_status` 可能一直顯示 RUNNING，終端機輸出也讀不到。處置見第 3 節：約 4 小時仍沒有印出任何固定行才執行一次 `resume-check`；`RUNNING` 就停止並回報，不得中止 run；`COMPLETE` 而回覆不在已擷取的輸出中時，由 USER 讀取 `executor-reply.txt`。本批預期 production 約 95 分鐘，遠低於 4 小時。
- 第 4 關（PRECOMMIT）耗時約 38 至 53 分鐘（實測 2262 至 3176 秒），是 run 內最長的單一步驟，其逾時由 runner 自己的 bounded process 管理，與 IDE 的命令逾時無關。
- 觀察（B117-TD207-TD213-PROMPT-BRIEF-SWEEP-R1-261225，2026-12-26，`runner_update=true`）：第一次 `run` 於 `21:09:41` 依正常停點印出 `RUN_STOPPED CODE=RUNNER_UPDATED NEXT=generate`（exit 5，`halted=None`、無 S1 行、前 5 步全 `STEP_PASS`）；Executor 僅文字回覆「再次執行一次」而未實際啟動第二次 `run`，且中途訊息誤帶固定署名行（同類再發 `TD-099`，登錄 `TD-229`）。經 USER 提醒後第二次 `run` 於 `21:24:16` 啟動並完成全部步驟（`TIMING elapsed_sec=8498.0`，`main=4de121924f4c88d4c469037b81ce2583397f7922`）。判定非 S1、不登記 `s1-registry.json`；根除項登錄 `TD-228`（由 runner 自行接續一次，參數傳遞不使用環境變數），過渡期間於 `prompt_builder.py` 第五節第 2 項要求同一輪直接重跑並附 USER 提醒文字。
- 觀察（B117-G7B1-ARCHIVE-MECHANISM-R2-261117，2026-11-17，第二個以單一 `run` 執行之 native_preview production 批）：runner 固定行（前任審查官 AUD-CLAUDE-261115 以 reply_check 核對格式後紀錄；新任未見 Executor 回覆原件，數值未獨立量測）：`TIMING elapsed_sec=7009.6`（約 117 分鐘）；晉級批 `elapsed_sec=554.5`。INFERENCE（依 G7-a 之步驟耗時，約 40 分鐘重複）：完整第 4 關在預演之模擬內與 precommit 各跑一次，故 X 案（B117-XPREVIEW-QUICK-R2-261118）把預演內之第 4 關改為只收集；效果以快速模式生效後第一個 native_preview 批之 TIMING 判定（UNKNOWN，目前無實測）。
- 觀察（B117-G7A-CONTRACT-STATE-R2-261117，2026-11-17，第一個以單一 `run` 執行的 production 批，native_preview）：runner 固定行（FACT，經審查官以 reply_check 核對格式，數值未獨立量測）：全部步驟 STEP_PASS、S1 NONE、`halted=None`，`TIMING elapsed_sec=6185.0`（約 103 分鐘），第 4 關 `GATE_BUDGET_WARN elapsed=2539.842 limit=3600 pct=70.6`（警告，非失敗）；晉級批 `elapsed_sec=642.5`。FACT：約 103 分鐘的單一 run 命令在 IDE 內跑完，第 5 節之 210 秒閒置檢查沒有停止該 run。INFERENCE（單次樣本）：閒置檢查未被 IDE 的 Git 整合干擾；Executor 在晉級批先回了一則「背景執行中」訊息，其後才是固定行，所以 IDE 顯示背景執行不代表失敗。
- 觀察（B117-G5B2-RUN-ONLY-R2-261116 之晉級批，2026-11-17）：Windows 原生第一次真實 `run` 是晉級批（非 native_preview，沒有第 5 節的閒置檢查）。runner 固定行（FACT，審查官以 reply_check 核對）：STEP_PASS preflight、verify、promote、postmain，`MAIN … | POST-MAIN CI PASS | S1 NONE`，`TIMING elapsed_sec=528.9`（約 8.8 分鐘）與 `STATE done=preflight,verify,promote,postmain halted=None`。Executor 自述（INFERENCE，經 USER 轉交，非 runner 輸出）：IDE 中途顯示命令在背景執行並列出已完成的步驟，之後正常等到命令結束。一次觀察的結論：約 9 分鐘的單一命令 run 在 IDE 可正常完成，沒有被判逾時或殺掉；這不保證更長的命令。
- 第一個以 `run` 執行的 production 批（B117-G7A-CONTRACT-STATE-R2-261117）已完成觀察，見下一項。仍為 UNKNOWN：超過約 2 小時之單一命令在 IDE 的逾時與輸出擷取、第 3 節的 4 小時規則實際行為。USER 2026-11-17 表示不做 IDE 觀察，此後審查官只以 runner 固定行與 Executor 回覆為證據，不再追問 IDE 畫面行為。

## 8. 測試與證據

位置判定、續跑、鎖、符號連結、中斷、主程式分派與 RUNNER_UPDATED、閒置檢查的測試在 `scripts/tests/test_batch_runner.py`（名稱含 `test_g5b_` 與 `test_g5b2_`）；以 run 演練的批次模擬與日誌格式在 `scripts/tests/test_batch_sim.py`、`scripts/tests/test_native_preview.py`；命令清單與固定文字在 `scripts/tests/test_prompt_builder.py`；PRESTART 在 `scripts/tests/test_delivery_pack.py`。

## 9. 環境同步衛生守衛與寫前乾淨拒絕（`TD-188`／`C1`–`C4`）

- **行程探針正向自檢（`C1`）**：`check_sync_client_stopped` 透過 Win32 `CreateToolhelp32Snapshot`（顯式 `HANDLE`／`dwSize`／`ERROR_NO_MORE_FILES == 18` 與 `CloseHandle`）或 `/proc/<pid>/comm` 列舉行程，強制確認包含目前 `os.getpid()`，缺漏或錯誤一律 `SYNC_CLIENT_PROBE_FAILED`，發現 `GoogleDriveFS` 前綴一律 `SYNC_CLIENT_RUNNING`。
- **工作樹同步衛生（`C2`）**：`check_worktree_sync_hygiene` 跳過 `.venv` 與 `node_modules`，對每個目錄與檔案改以 `os.lstat`（不採 Windows `DirEntry.stat()`）、`os.walk(..., onerror=...)` fail-closed，阻擋 `W2_DESKTOP_INI_FOUND`、非 `.git/objects/` `st_nlink != 1`（`W2_HARDLINK_FOUND`）、`S_ISLNK`／`st_reparse_tag`／`0x400` reparse／junction（`W2_REPARSE_FOUND` 且不往下走）、`git fsck` 損毀（`W2_GIT_FSCK_FAILED`）或逾時（`W2_GIT_FSCK_TIMEOUT`），並輸出 `SYNC_HYGIENE_OK`／`SYNC_HYGIENE_SLOW`（`budget_sec=30.0`）。
- **寫產物前乾淨拒絕（`C3`）**：`prompt_intake` 寫入 `.git/<TASK_ID>-prompt.txt` 前、`run_all` 開鎖前與 `main` 在 `control is None` 呼叫 `precontrol_start_guard` 前，若環境前置失敗則印 `PRECONDITION_REFUSED CODE=…`／`RUN_REFUSED CODE=…` 並回傳非零（不建立 `.git/<TASK_ID>-*` 產物），排除環境問題後得以相同 `TASK_ID` 重跑而不觸發 `TARGET_EXISTS`；執行中途 `save_control` 仍維持標準 `Halt`/`S1`，`write_new_artifact` 與 `save_control` 寫後即時驗證 `_verify_regular_unlinked_file`（失敗報 `ARTIFACT_POSTWRITE_TAMPERED`）。`D-S1-PRECOND-261213`（`TD-193`）已正式寫入 `docs/TASKBOARD.md` `D6` 計數定義（二）並機械化於 `scripts/cap_count.py`（`--mode precond`／`--mode all` 輸出非阻擋公開欄位 `precond_clean_refusal`：掃描最近 20 筆非只讀 `AUDIT-LOG.md` 列之顯式 `PRECOND_CLEAN_REFUSAL=<CODE>:<TASK_ID>` 標記，不算 S1、不歸零 `D6`，達 `threshold=2` 標記 `defect_flag=true` 視為流程缺陷）。`M-261213-1210-SO-1 N1`（`delivery_pack.py` `desktop.ini` 加 `-Attributes !ReparsePoint`）經 `M-261228-0000-SO-1` `B2` 實測無效並更正為不修（`batch_runner` `check_worktree_sync_hygiene` 已於寫產物前以 `W2_REPARSE_FOUND` 擋下）。
- **`FAILURE_CLASSES` 範圍明細（`C4`）**：`ARTIFACT_HARDLINK_UNSAFE`、`ARTIFACT_REPARSE_POINT`、`ARTIFACT_SYMLINK`、`ARTIFACT_NOT_REGULAR` 與 `GIT_DIR_LINK_OR_MISSING` 納入 `batch_runner.FAILURE_CLASSES`，免於退化成 `DETAIL_UNAVAILABLE`。

## 10. 閱讀版提示詞摘要 `.git/<TASK_ID>-brief.txt`（`TD-207`）

- **權威來源（`N2`）**：`.git/<TASK_ID>-brief.txt` 僅為閱讀用副本，由 `scripts/prompt_intake.py --brief` 自同份 SHA-256 驗證之 `.git/<TASK_ID>-prompt.txt` 決定性推導（保留第一至六節、`AUDITOR_SELFCHECK_JSON`、`PROMPT_MANIFEST` 與 `EXECUTION_CONTRACT`，其餘機器區塊換為單行 SHA-256 參照）；授權、runner 執行與上下文遺失恢復唯一權威來源仍為 `.git/<TASK_ID>-prompt.txt`。
- **雙檔寫入順序（`N1`）**：`--brief` 模式先以獨占寫入並驗證 `-brief.txt`，最後才寫入並驗證 `-prompt.txt`，使 `-prompt.txt` 存在即代表接收完成；既有目標摘要固定包含 `brief=MISSING|SAME|DIFFERENT|UNREADABLE`，只有 brief 而缺 prompt 時顯示 `prompt=MISSING`。
- **回退路徑與門檻（`B1`）**：`SPEC_FLAGS` 宣告 `prompt_brief` 後，每批 `production` spec 必載 `True`（預設）或 `False`；設 `False` 時須在 `definition.json` 寫 `prompt_brief_fallback_reason` 並印入第一節「已裁決範圍」，全鏈回退現行 `-prompt.txt` 路徑。`25,000 B`／`300` 行門檻僅於 `prompt_builder.py` 建置時檢查（`PROMPT_BRIEF_TOO_LARGE`）。
