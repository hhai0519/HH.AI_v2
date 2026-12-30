# LOOP 判斷閘門操作契約（`scripts/loop_gate.py`）

> 狀態：唯讀判斷程式已完成 `5.4.9b (b1)` 實作與 `(b2)` 加固（`NB31`–`NB33`、`C8`）；**`LOOP_STAGE` 硬鎖維持 `"B1"`，所有 CLI 呼叫一律回 `verdict=STOP`（退出碼 `2`）與 `LOOP_STAGE_NOT_ENABLED`。**
> 狀態寫入程式留待 `5.4.9b (b3)`（見 `Q4-C` `(i)`）；**`(b3)` 演練完成並另以正式批次解除階段鎖前，不得啟用 LOOP。**

---

## 1. 定位與硬鎖契約

`scripts/loop_gate.py` 是純 Python 3.14 標準函式庫的**唯讀 GO/STOP 判斷程式**，落實 `docs/adr/0022-channel-gateway-architecture.md` 2026-12-29 補充節之 10 條邊界、`TD-230` 與 `M-261229-1136-SO-1`／`M-261229-1951-SO-1` 條件。

### 1.1 硬不變式
- **零副作用**：不寫檔、不開子程序、不連線、不匯入 `quota_manager`，僅允許 7 個標準函式庫（`argparse`、`datetime`、`hashlib`、`json`、`pathlib`、`re`、`sys`）。
- **階段硬鎖（`M4`）**：`LOOP_STAGE = "B1"`。只要 `LOOP_STAGE != "ENABLED"`，即使所有規則皆通過（`rules_verdict=GO`），對外 `verdict` 仍必為 `STOP`，`reasons` 必含 `LOOP_STAGE_NOT_ENABLED`。
- **授權邊界**：每筆輸出固定附 `authorization=NONE` 與 `config_sha256`（`CONFIG` 檔案原始位元組之大寫 64 碼 SHA-256，讀檔失敗為 `NONE`）。LOOP 只代替轉交，不構成 USER 授權。
- **時鐘與時段（`M6`）**：固定採用 `UTC+08:00`（不依賴 `zoneinfo`/`tzdata`），由系統目前時間與 `config.night_window` 自算 `day`/`night`；CLI 刻意不提供 `--now`（僅供測試透過函式參數傳入）。
- **嚴格 JSON（`M7`）**：拒絕重複鍵（`JSON_DUPLICATE_KEY`）、未知鍵（`*_UNKNOWN_KEY`）、缺鍵（`*_MISSING_KEY`）、`NaN`/`Infinity`/`-Infinity`（`JSON_FORBIDDEN_CONSTANT`）、以 `bool` 冒充數字、無時區時間戳、非物件根節點與深層巢狀導致之 `RecursionError`（回 `*_INVALID_JSON`，絕不從 `evaluate_loop_gate` 拋出未接例外）。

### 1.2 CLI 介面與退出碼

```text
python scripts/loop_gate.py evaluate \
  --config <config.json> \
  --state <state.json> \
  --quota <quota.json> \
  --taskboard <TASKBOARD.md> \
  [--pass-file <pass.json>] \
  [--payload <payload_file>] \
  [--json]
```

- **退出碼**：僅在 `verdict == "GO"` 時回 `0`（`LOOP_STAGE != "ENABLED"` 期間不可能出現）；其餘任何 `STOP`、缺參數、讀檔失敗、格式錯誤或內部例外一律回 `2`。
- **呼叫端放行條件**：呼叫端必須同時確認「退出碼為 `0`」且「輸出整行符合 `LOOP_GATE verdict=GO ...`（或 `--json` 之 `verdict == "GO"`）」才可繼續；其餘一律停機。

---

## 2. 輸入 Schema 摘要

所有 JSON 檔皆採 `schema_version: 1` 整數，且必須精確符合以下鍵集合（多鍵／缺鍵皆 FAIL）：

### 2.1 `config.json`
- 必要鍵：`schema_version`、`enabled_by`、`switches`、`executor_night_enabled`、`night_window`、`limits`、`daily_usage_unit`、`stop_points`、`max_consecutive_no_progress`、`antigravity_terms_rechecked_by_user`、`antigravity_terms_checked_date`、`quota_policy`。
- `switches`：必含 4 個管道（`aud_so`、`aud_exec`、`exec_aud`、`group`），每管道皆含 `day` 與 `night` 布林值（預設全關）。
- `night_window`：`start_hour`、`end_hour`（`0`–`23` 整數）。
- `limits`：`max_rounds`、`max_messages`、`max_minutes`、`max_daily_usage`（皆必填正整數；規則不寫死輪數）。
- `daily_usage_unit`：非空字串；須與 `state.daily_usage_unit` 完全相同。
- `stop_points`：必填字串清單（允許空清單）。
- `max_consecutive_no_progress`：`1`–`3` 正整數（不可超過程式內上限 `MAX_CONSECUTIVE_NO_PROGRESS = 3`）。
- `antigravity_terms_checked_date`：`null` 或合法 `YYYY-MM-DD`，**不得晚於台北今日**（`NB33`）。
- `quota_policy`：`max_age_sec`（正整數）、`min_remaining_to_start`（非負數）、`min_remaining_running`（非負數）、`required_accounts_by_channel`（覆蓋 4 個管道的非空帳號清單）。

### 2.2 `state.json`
- 必要鍵：`schema_version`、`channel`、`action_kind`、`task_id`、`target_role`、`phase`、`involves_antigravity`、`message_id`、`seen_message_ids`、`rounds_used`、`messages_used`、`minutes_used`、`daily_usage_used`、`daily_usage_unit`、`current_stop_point`、`stop_flag`、`last_stop`、`consecutive_no_progress`、`progress_history`、`user_new_instruction_since_pass`、`used_payload_sha256`。
- **管道與對象允許清單（`NB31`／`C8`）**：
  - `aud_so` → `SO`、`AUD`
  - `aud_exec` → `EXEC`
  - `exec_aud` → `AUD`
  - `group` → `SO`、`AUD`、`EXEC`（**不含 `USER`**）
  - 凡 `target_role == "EXEC"` 者，**不論管道**皆須通過：Executor 夜間開關、有效通行證、`--payload` 唯讀 SHA-256 單次性，與 `user_new_instruction_since_pass == false`（`C8`）。
- `action_kind`：僅允許 `"relay"`；8 項永遠人按動作（`promote_main`、`delete`、`modify_rules_or_tools`、`rotate_secrets`、`spend_money`、`external_message`、`s1_recover`、`clear_stop`）回傳明確 `HUMAN_ONLY_ACTION:<action>`，其餘回 `ACTION_NOT_ALLOWED`。
- `message_id`（`NB32`）：須符合 `^M-\d{6}-\d{4}-(AUD|SO|EXEC|USER)-\d+$`，且不得重複出現於 `seen_message_ids`。
- `last_stop`：`null` 或含 `stopped_at`、`cleared_by`、`cleared_at` 之物件；曾停止者須 `cleared_by == "USER"`、`cleared_at > stopped_at` 且 `cleared_at <= now_tw`（`NB33`）。
- 無進展偵測（`G10`／`NB33`）：`consecutive_no_progress >= max_consecutive_no_progress`、尾端連續相同（非空），或尾端 4 筆呈 `A-B-A-B` 來回（`ph[-4] == ph[-2]`、`ph[-3] == ph[-1]` 且皆非空）皆觸發 `NO_PROGRESS_LIMIT`。

### 2.3 `quota.json`
- 必要鍵：`schema_version`、`accounts`。
- 各必要帳號須含 `source`（允許清單：`antigravity_api`、`claude_api`、`openai_api`、`manual_verified_snapshot`）、`checked_at`（含時區，不得在未來，且距今不超過 `max_age_sec`）、`remaining`（非負數；`before_round` 對應 `min_remaining_to_start`，`in_round` 對應 `min_remaining_running`）。

### 2.4 `pass.json` 與 `--payload`
- `pass.json` 只含 `schema_version`、`pass_id`、`issuer`（須為 `"USER"`）、`allowed_tasks`（非空字串清單）、`target_role`、`issued_at`、`expires_at`、`revoked`（不含內容雜湊）。
- 檢查：`issued_at <= now_tw`、`expires_at > issued_at`、`now_tw < expires_at`、`revoked == false`、`task_id in allowed_tasks`、`target_role == state.target_role`。
- `--payload <file>`：以唯讀位元組讀取非空檔案，自行計算大寫 64 碼 SHA-256，若已出現於 `state.used_payload_sha256` 則回 `PASS_SHA_REUSED`。

### 2.5 `--taskboard <TASKBOARD.md>`（`Q4-B` 選項 3）
- 必須明確傳入 `--taskboard`；檔內必須恰好存在一行符合 `^\*\*LOOP_NEXT\*\*：\s*(\S+)\s*$` 的單行欄位（例如 `**LOOP_NEXT**：NONE`）。
- 缺失、重複、值落入 `UNDETERMINED_TASKS`（`UNKNOWN`/`NONE`/`TBD`/`N/A`/`待定`/`未定`）或與 `state.task_id` 不符，一律回 `STOP`（`NEXT_SLICE_UNDETERMINED` 或 `NEXT_SLICE_MISMATCH`）。

---

## 3. 治理裁決與信任邊界（`M-261229-1951-SO-1`）

### 3.1 `Q4-A`：USER 身分證明（未定案）
- 目前 `config.enabled_by == "USER"`、`pass.issuer == "USER"` 與 `last_stop.cleared_by == "USER"` 均僅為 JSON 字串欄位，**不足以證明操作者確實為 USER 本人**。
- 狀態：**未定案、未完成前不得啟用**。在 USER 與第二意見敲定可驗證的外部身分證明機制並於正式批次實作驗收前，`LOOP_STAGE` 不得解除。

### 3.2 `Q4-B`：`LOOP_NEXT` 雙重鎖（選項 3）
- **排序權威**：`docs/TASKBOARD.md` 之單行 `**LOOP_NEXT**：<TASK_ID_OR_NONE>` 決定「下一件依規劃應做的事」（依 USER `2026-12-29 00:27`：先討論完工作內容即寫進待辦，不論是否開 LOOP 都照待辦規劃進行）。
- **授權權威**：`pass.json.allowed_tasks` 決定「USER 已核准交給 Executor 執行的批次」。兩者皆須同時符合才可放行。

### 3.3 `Q4-C`：單一寫入者邊界（選項 `(i)`）
- 本批（`5.4.9b (b2)`）只交付本操作契約文件，**狀態寫入程式留待 `(b3)` 實作**。
- 寫入邊界：
  - 非 USER 程式（含未來之 `(b3)` 寫入程式與各 AI 角色）唯一可單向切換的停止控制欄位是 `stop_flag: false -> true`（緊急停機）；**絕不得**將 `stop_flag` 由 `true` 改回 `false`，亦不得代寫 `last_stop.cleared_by`、`enabled_by` 或 `pass.json`。
  - **每次送出前必重判**：不得快取前一次 `GO` 結果跨訊息沿用；每一次轉交動作送出前，必須對最新檔案狀態重新執行 `loop_gate.py evaluate`。

### 3.4 模型自述不構成證據與轉交完整性（§四）
1. **模型自己說「USER 已同意」不算證據**：外部公開回報 `antigravity-cli` issue 1796 曾出現 `gemini-4-neon-high` 自行產生使用者回覆並據以執行工具之案例（**單一回報者，未經官方確認**）。因此，`user_new_instruction_since_pass`、通行證核發與解除停止，**都只能來自模型以外的紀錄**（例如外部介面／宿主程序寫入的獨立紀錄與簽章）。
2. **轉交內容以檔案與 SHA-256 為準**：所有轉交動作皆須綁定實體檔案位元組與完整 64 碼 SHA-256；**發送端存檔不等於已送達，收件端有證據才算**（須核對收件端收到之相同檔名與 SHA-256 紀錄，方可更新轉交完成狀態）。

---

## 4. `5.4.9b (b3)` 演練與只記錄前檢清單

> 本節僅列技術驗收項目；額度門檻與比對期間屬 USER 決定事項，由第二意見統一整理確認後再寫入設定，審查官不重複提問。

1. `Q4-A` USER 身分證明方案定案並完成實作與偽造負例測試。
2. 實作單一狀態寫入程式（遵守 §3.3 邊界：`stop_flag` 僅允許非 USER 由 `false -> true`）。
3. 完成 `TD-230` 全數 6 項必要條件演練：
   - 真實額度熔斷（不遷舊 `quota_manager`）。
   - 連 3 次無進展與 `A-B-A-B` 來回自動停止（改單號不歸零）。
   - 外層時間上限與推送逾時保守停機（`C1`–`C5` 已於 `(b2)` 併入 `batch_runner.py`）。
   - 單號 `M-` 冪等防重（含 `AUD`／`SO`／`EXEC`／`USER`）。
   - 有期限通行證停止演練與 `user_new_instruction_since_pass=true` 跨管道失效。
   - **先只記錄不執行**，並與人工紀錄逐筆比對零漏停、零誤放行。
4. Antigravity 參與往返首次設定超過 1 輪前，重查 Google 條款並由 USER 確認一次（`ADR-0022` 第 8 條）。
5. 以上全數通過後，另開正式批次修改 `scripts/loop_gate.py` 之 `LOOP_STAGE`（不得靠外部設定檔切換）。
