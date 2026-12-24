# Channel Gateway Scoped Rules

本文件定義在 `runtime/channel-gateway/` 目錄及其子目錄下工作時必須遵守之範圍受限規則（Directory-Scoped Rules）。
架構決策脈絡見 `docs/adr/0022-channel-gateway-architecture.md` 與 `docs/adr/0023-channel-gateway-state-store-sqlite.md`。

---

## 1. 唯一權威運作狀態來源 (Operational State Source)

- 所有 Channel Gateway 之通道控制狀態（ChannelControl）、入站收件箱（Inbox）、接收游標（Ingest Cursor）與未來出站狀態（Outbox），唯一權威持久化路線為 **SQLite / `node:sqlite`**（ADR-0023 D27）。
- 依 TG-MVP-08 / T9 架構裁決，舊版過渡性 JSON 運作模組（`durable-state-store.js`、`channel-state-recovery.js`、`channel-state-persistence.js`）已正式自版本庫退役並移除，專屬測試亦一併除役；SQLite / `node:sqlite` 仍為唯一權威運作狀態來源。
- 嚴禁重新建立 `durable-state-store.js`、`channel-state-recovery.js`、`channel-state-persistence.js` 作為運作狀態路徑，亦嚴禁新增任何新的 JSON 運作狀態寫入器、相容性 shim 或快照儲存邏輯。
- 嚴禁恢復 `channel-gateway-state.json` 之運作持久化路徑；歷史設計對照與溯源僅保留於 Git 歷史紀錄與 ADR-0023，不屬於 active runtime 表面。
- 檔案系統歸檔與附件例外（ADR-0022 D22 / D17，見 §12）維持不變。

## 2. SQLite PRAGMA 契約 (PRAGMA Contract)

未來 SQLite 儲存庫（Repository）連線初始化時，必須設定並讀回驗證以下 PRAGMA：
- `PRAGMA journal_mode = WAL;`（讀回必須為 `wal`）
- `PRAGMA synchronous = FULL;`（讀回必須為 `2`）
- `PRAGMA foreign_keys = ON;`（讀回必須為 `1`）
- `PRAGMA busy_timeout = 5000;`（讀回必須為 `5000`）

啟動時若任一項讀回值不符，必須 **FAIL-CLOSED** 立即中止啟動。
T6 階段正式採用 `busy_timeout = 5000`（5000ms），其基礎為 T1 Windows spike 經 606 秒 Defender 並行讀寫實測 0 unrecovered lock 驗證之數值。

## 3. 交易邊界強制 (Transaction Boundary)

- 通道控制接管（takeover）、訊息領取（claim）、狀態變更等任何具備狀態轉移副作用之操作，必須在 SQLite 交易 **COMMIT 成功後**，始得將 success 結果回傳給呼叫端。
- 在 SQLite 交易邊界機制（T7 階段）正式建立前，嚴禁重啟或復活舊 Wave 2H 基於 JSON 快照的協調器。

## 4. 事件去重、邏輯訊息身分與游標原子性 (Event Dedup, Message Identity & Cursor Atomicity)

- **事件去重 (Event Deduplication)**：事件層級防重之 Canonical Key 為 `(account_id, platform_event_id)`，由 `inbound_event` 資料表之 `UNIQUE(account_id, platform_event_id)` 提供硬性 DB 約束。
- **邏輯訊息身分 (Logical Message Identity)**：`inbox` 表之 `UNIQUE(account_id, platform_msg_id)` 保留為邏輯訊息身分約束，用途為邏輯訊息查詢、回覆授權（Reply Authorization）及編輯/收回關聯（Edit/Unsend Correlation），不得再視為事件去重鍵。
- **真實重複事件 (True Duplicate Event)**：相同 `(account_id, platform_event_id)` 之重放為冪等零副作用（Zero Mutation）：不新增事件、不異動收件箱、不確保/建立通道控制列、不推進或變更游標。
- **相同訊息不同事件 (Same Message ID, New Event ID)**：相同 `platform_msg_id` 但不同 `platform_event_id`（如編輯或更新事件）不得因邏輯訊息 ID 相同而直接判定為重複事件。
- **游標能力與交易邊界 (Cursor Capability & Transaction Boundary)**：
  - 具游標能力（Cursor-enabled）之平台：事件/訊息持久化結果與游標推進決策必須在同一 SQLite 交易內完成，杜絕長輪詢重啟重複拉取或斷線漏訊。
  - 無游標能力（No-cursor）之平台（如 LINE）：不得偽造游標數值或時間戳，亦不得建立偽造之 `ingest_cursor` 記錄。
- 帳號切換（Account Switch）與 Bot 身分切換之游標與去重，亦必須納入交易邊界處理。

## 5. SQL 查詢安全 (SQL Safety)

- 所有資料庫查詢與更新必須一律使用 **Prepared Statements 與 Parameter Binding**。
- 嚴禁使用字串拼接（String Concatenation）或樣板字串（Template Literals）組裝 SQL 數值。

## 6. 資料庫綱要遷移與生命週期排序 (Schema Migration & Lifecycle Ordering)

- 資料庫綱要必須版本化（Versioned Schema，如 `schema_version` 表格）。
- 綱要變更僅允許向前遷移（Forward-only migrations）；TG-MVP-13 綱要版本為 **v7**（引入 `terminal_reason_code` 欄位支援終態失敗原因持久化查詢；v6 引入 `outbox` 表格支援可靠出站佇列；v5 引入 `updated_at_ms` 支援跨週重置）。
- 執行任何綱要遷移前，必須具備經驗證之備份。
- **程序關閉順序契約 (Shutdown Ordering Contract — M2 / TG-MVP-13 R3)**：
  1. 優先呼叫 `TelegramInboundAdapter.stop()` 中止長輪詢與重試定時器。
  2. 停止 Local API 伺服器接受新連線並關閉。
  3. 發起 `OutboxWorker.stop()`（停止後續排程，但不立即阻塞等待完全靜止）。
  4. 發起並等待 `TelegramOutboundAdapter.stop()` 完成（中止進行中交付請求並靜止；active delivery 結算前不得歸零 Telegram Token Buffer）。
  5. 待出站配接器交付結算後，始等待 `OutboxWorker` 完全靜止與狀態持久化（quiesced & persisted）。
  6. 歸零 Local API HMAC 機密緩衝區。
  7. 始得呼叫 `BackupRuntimeOwner.stop()` 或關閉底層 SQLite 儲存庫（`repo.close()`）。
  8. Telegram 配接器嚴禁自行關閉儲存庫（Adapter must not close repository）。

## 7. 備份機制與衛生治理 (Backup & Hygiene — TG-MVP-09 / TG-MVP-09A)

- 運行中的 SQLite 資料庫嚴禁使用作業系統檔案複製（`fs.copyFile` / `Copy-Item`）作為標準備份手段。
- 備份必須使用 SQLite 原生支援之 **`VACUUM INTO`** 或經嚴格驗證之線上備份 API。
- **唯一備份原語不變量**：T11A `SqliteStateRepository.createVerifiedBackup()` 為唯一生產備份操作原語，嚴禁改寫內部驗證核心或建立第二套備份實作。
- **固定常數與排程週期**：保鮮度門檻固定為 24 小時（`BACKUP_FRESHNESS_THRESHOLD_MS = 86_400_000`），檢查間隔固定為 1 小時（`BACKUP_CHECK_INTERVAL_MS = 3_600_000`），嚴禁由環境變數、Local Config 或 CLI 覆寫。
- **單一驗證備份目錄**：備份檔案唯一合法存放路徑為 `stateRoot/backups/` 子目錄。僅允許在已通過安全驗證之 canonical `stateRoot` 底下，由 Gateway 自行建立並維護 `backups/` 子目錄（`ensureBackupsDirectory`）；除此以外維持 Zero Directory Auto-Create 原則。
- **舊版備份平滑過渡**：啟動與排程時自動偵測 `stateRoot` 根目錄殘留之歷史正規備份檔案（`channel-gateway-state.backup-*.sqlite3`），透過 `fs.renameSync` 平滑遷移至 `stateRoot/backups/` 並納入統一保留管理。
- **啟動與關閉語義**：啟動時僅執行保鮮度檢查，無合規備份或最新備份已逾期（age >= 24h）時方建立一份備份，嚴禁無條件啟動備份；進程關閉時不觸發關閉備份。
- **耐久保鮮度證據**：僅以 `stateRoot/backups/` 下合規命名之備份檔案（`channel-gateway-state.backup-v{N}-{uuid}.sqlite3`）的正規非符號連結最大有效 `mtimeMs`（<= nowMs）作為保鮮度判準。
- **容量保留與最少數量下限**：Local Config schemaVersion 3 新增 `backup` 區塊（單位為十進位精確位元組 exact decimal bytes，預設 `maxTotalBytes: 1_000_000_000` 即 1,000,000,000 位元組，嚴禁宣告為 1 GiB，`minKeepCount: 3`），維持 v2 雙向相容。`totalBytes` 嚴格定義為受管正規備份之總位元組數（managed canonical backup bytes），不計入 `backups/` 內未受管之非正規檔案。實施容量驅動保留（無天數年齡限制），嚴格保障最少保留最新 3 份合規備份（Floor of 3）。
- **決定性清理**：清理時機嚴格限制於「新備份成功驗證寫入後」，備份失敗時嚴禁刪除任何既有備份。超額清理依 `mtimeMs` 由舊至新排序，平局時以檔名字典順序打破。
- **剩餘空間雙倍安全檢查**：執行備份前必須檢查磁碟剩餘空間（`bavail * bsize` >= `2 * dbSize`）；空間不足時安全跳過備份，不呼叫 `VACUUM INTO`，記錄 `INSUFFICIENT_FREE_SPACE` 診斷，進程維持正常服務。
- **備份健康狀態原子寫入**：備份健康狀態動態評估（`OK`、`WARN`、`ALERT`）並以非敏感格式寫入 `stateRoot/backup-health.json`（非 `backups/` 子目錄內），嚴格透過 Channel Gateway 專屬 task-local bounded atomic JSON writer 確保原子性（不採用 `shared/atomicFs.js`，保持 09A 零修改）。ALERT 包含 `NO_SUCCESSFUL_BACKUP_48H`、`CONSECUTIVE_BACKUP_FAILURES`、`SINGLE_BACKUP_EXCEEDS_CAPACITY`、`INSUFFICIENT_FREE_SPACE`、`FREE_SPACE_CHECK_FAILED`、`BACKUP_DIRECTORY_UNAVAILABLE`、`BACKUP_INVENTORY_UNAVAILABLE`。
- **隱私與機敏資訊安全防護**：備份健康狀態與所有排程日誌絕對不得包含任何本機路徑、資料庫完整路徑、原始例外訊息、Token 或訊息內容；診斷日誌僅輸出受控枚舉名稱。
- **重入與重疊防護**：單一實例保持 in-flight 旗標，重入或重疊 tick 一律略過（skip），不佇列排隊、不並行備份。
- **非致命失敗處理**：定期掃描或備份失敗時僅記錄邊界明確且不含機密之診斷，服務保持運作（不 process.exit、不立即重試、不指數退避），留待下一個正常 1 小時 tick 重新評估。
- **過渡期進程內執行擁有者**：`BackupRuntimeOwner` 僅負責最小進程內生命週期配對（open repo -> start scheduler; stop scheduler -> close repo），不是 daemon、不是 OS 服務、不安裝訊號處理器、不決定最終 Gateway 生命週期排序（留待 TG-MVP-10/11 組合），嚴格禁止建立第二個背景守護行程。
- **靜態加密與 Node 監控點**：TG-MVP-09A 狀態資料庫與備份清理衛生規範（實作候選中，等待外部審查 / implementation candidate / awaiting External Macro audit）。備份維持 SQLite 原生格式，不引入應用層加密；磁碟靜態資料加密為使用者作業系統層級責任（USER_RESPONSIBILITY BitLocker on Windows）。持續監控 Node 內建 `node:sqlite` 版本穩定性。
- **同步事件迴圈特性**：`node:sqlite DatabaseSync` 與 `VACUUM INTO` 為同步操作，執行期間可能短暫阻塞 Event Loop；本階段接受 pre-go-live 小規模資料庫之每日單次備份前提。

## 8. 資料庫存放位置防護 (Database Location Guard)

- 資料庫存放路徑僅能來自 ADR-0022 D24 所定之外部本機設定（Repo-External Local Config）。
- 嚴禁將資料庫建立於 OneDrive、同步資料夾、UNC 網路掛載路徑（包含標準 UNC 與擴充 UNC `\\?\UNC\`）、系統關鍵目錄或 Git 版本庫根目錄。
- 路徑保護守衛（`assertSafeStateRootLocation`）必須由程式機械式強制檢驗；守衛僅限於 `stateRoot`，不誤判位於 redirected Desktop 之 `archiveRoot`。


## 9. Node.js 版本與測試治理契約 (Node Prerequisite & Test Governance)

- `.nvmrc`（`24.21.0`）為相容性基線與 CI 最低驗證版本之唯一版本來源；`package.json` 和 `package-lock.json` 的 engines.node 必須一致，使用 `>=24.15.0` 作相容下限並保持上限開放。新 Node 主版本須經完整受影響功能測試，不能僅因滿足 engines 而宣稱安全或遷移完成。本機 production admission 實際版本下限為 max(.nvmrc, engines)＝24.21.0；開放上限不表示所有未驗證主版本均已核准。
- Ubuntu Canonical Verify 與 Windows Gateway CI 兩個既有必需 job（`verify`、`gateway-windows`）均先使用 `.nvmrc` 基線，再使用 repo 根目錄 `.node-lts-version` 精確釘選的 Node LTS 執行各自完整驗證（該檔是第二驗證版本唯一來源，升版必須由 G12／B-126 重新驗收）；任一版本失敗則原必需 job 失敗，嚴禁以允許失敗或 job 分離弱化保護。Windows Node 26 原生驗證與雙版本退場期限由 G12／B-126 管理；釘選版本的同主版本安全修補（例如 Node 26 patch 升版）以及 `.nvmrc` 的 Node 24 在 2028-04 EOL 前之升版／退場均屬該 owner 的可驗證工作，必須以新作者批重新驗收並更新兩個來源檔，不自動漂移。本節不宣稱已完成。
- **Windows PowerShell 本機 npm 指令規則**：當 Windows PowerShell ExecutionPolicy 阻擋 `npm.ps1` 腳本執行時，本機命令一律改用 `npm.cmd`（例如 `npm.cmd --prefix runtime/channel-gateway test`）。**嚴禁** 透過 `Set-ExecutionPolicy` 削弱作業系統安全原則僅為執行測試；CI 與工作流行為維持不變。
- Gateway Node 測試一律由 `tests/*.test.js` 自動探索（Automatic Discovery），嚴禁回到手工登錄測試檔名。
- 測試跳過政策採 **零未註冊跳過（Zero Unregistered Skips）**：
  - Linux / Ubuntu 環境之核准跳過清單為 EMPTY（任何 skip 一律 FAIL）。
  - Windows 環境僅允許 `test-policy.json` 精確列出之平台能力限制跳過（Capability Skips）；清單項目代表許可（Permission）而非強制計數（Expected Count）。
  - 任何未註冊之 skip 或未完成之 TODO 一律視為 FAIL-CLOSED。
  - 新增任何 skip 許可必須經過有邊界之架構治理變更（Bounded Governance Change），執行者嚴禁自行擴充白名單。
- **有界標準 WSL 驗證閘門規則 (Bounded Canonical WSL Gate Rule — ENV-01)**：
  - **已知發行版 (Known Distro)**：`Ubuntu-24.04`。
  - **已知 Node 二進位路徑 (Known Node Binary)**：`$HOME/.nvm/versions/node/v24.21.0/bin/node`。
  - **驗證程序**：先以 `test -x` 驗證可執行，再比對 `--version` 精確等於 `v24.21.0`。
  - **不符處置 (FAIL-CLOSED)**：任一條件不符立即 Fail-Closed，映射為穩定錯誤代碼：
    - `exit 41` = `KNOWN_NODE_PATH_UNAVAILABLE`（已知 Node 路徑不存在或不可執行）
    - `exit 42` = `KNOWN_NODE_VERSION_MISMATCH`（已知 Node 版本與 `v24.21.0` 不符）
  - **生產驗證傳輸模式 (Production-Proven Transport)**：採 PowerShell here-string 導向 stdin，由 `wsl.exe -d Ubuntu-24.04 -- bash -c "tr -d '\r' | bash"` 接收執行。
  - **掛載工作區表徵 (Mounted Working-Tree Representation)**：`/mnt/c/<Windows-path-to-repo>`。
  - **工作區查證範圍**：閘門驗證的對象為當前掛載工作區（current mounted working tree），包含經授權之未提交候選變更（authorized uncommitted candidate changes）。
  - **已知目標驗證邊界**：僅允許針對已知目標（known-target）進行存在性與版本驗證，**嚴禁** 進行任何探索搜尋（discovery/search is forbidden）；嚴禁搜尋發行版、nvm、Node、PATH、設定檔（profiles）或檔案系統位置。
  - **非泛用宣告**：`bash -lc` 結合 nvm 函式 **NOT** 為 HH.AI_v2 標準 WSL 閘門適配器，亦不得將本規則泛化為通用之 Bash/Linux 主張。

## 10. 資料保留與清理邊界 (Retention & Cleanup)

- 訊息保留期過期清理必須與 ADR-0022 D22 之對話歸檔完成契約（Archive Completion Contract）協調，嚴禁在確認歸檔成功前先行刪除資料庫狀態。

## 11. 機敏資訊防護與機密提供者契約 (Secrets Protection & SecretProvider Contract)

- SQLite 資料庫嚴禁儲存 Telegram Token、LINE Secret、GitHub Credential 或任何明文密碼與私鑰。
- 帳號非機敏後設資料與金鑰儲存必須嚴格遵循 ADR-0022 D26、ADR-0026 及外部憑證契約。
- **SecretProvider 擁有權**：SecretProvider 為 Gateway 獨佔擁有之執行期基礎設施（Gateway-owned），禁止洩漏給 Agent。
- **v1 具體提供者**：v1 唯一核准具體提供者為 **Windows Credential Manager（`CRED_TYPE_GENERIC`）**。
- **精確 TargetName 查找**：僅允許精確正規化 TargetName 查找（`HH.AI_v2/channel-gateway/v1/...`），嚴禁列舉（no enumeration）憑證庫。
- **零備援提供者與零回退**：嚴禁環境變數回退（no env fallback）、嚴禁 Local Config 明文機密、嚴禁 AccountRegistry 機密值、嚴禁 DPAPI 檔案回退；憑證缺失一律 Fail-Closed。
- **零第三方依賴**：不引入 npm 機密管理套件或原生 Node 模組，由 Windows 內建 API 與受管橋接執行。
- **固定具名 Windows 使用者身分不變式**：生產 Gateway 與憑證配置必須運行於同一固定具名 Windows 使用者身分（fixed named Windows-user context），嚴禁以 S4U 或 LocalSystem/NetworkService 無使用者環境執行真實金鑰。
- **執行期專用 Buffer 暴露**：SecretProvider 輸出嚴格為二進位 `Buffer`，僅限執行期內部消費，禁止序列化為 JSON，禁止轉為字串印出。
- **消費者最佳努力歸零**：取用機密之 Consumer 在使用完畢後，應以最佳努力原則立即執行 `buf.fill(0)` 抹除，不宣稱完美記憶體抹除保證。
- **SecretRef 封閉不可變領域模型**：`SecretRef` 為封閉領域模型，建構後即透過 `Object.freeze` 深層凍結不可變；嚴格拒絕子類別（subclass）與原型覆寫。
- **提供者權威推導與目標語法斷言**：提供者嚴禁信任呼叫端傳入之 `getTargetName()`，必須自已驗證之語意欄位（channel, purpose, accountId）在內部重新推導規範 TargetName，並於啟動橋接前硬性斷言符合 `HH.AI_v2/channel-gateway/v1/...` 規範語法。
- **同步橋接有限逾時與熱路徑禁止 (F2-A)**：PowerShell 同步橋接必須設定有界逾時（預設 60000ms，上限 60000ms，Windows live 整合測試必須使用生產預設），逾時失敗一律 Fail-Closed 映射為 `PROVIDER_UNAVAILABLE`；SecretProvider 解析僅允許於生命週期受控點（帳號啟用、帳號切換、消費者初始化、明確憑證重新整理）執行，**嚴禁於熱路徑（hot path）訊息處理中作為每訊息同步查詢**。
- **原生指標單一擁有權與暫存位元組清理**：PowerShell 橋接腳本對 `CredRead` 取得之原生指標 `$pCred` 採 `finally` 單一擁有權釋放（`CredFree` 恰好一次）且立即歸零（`$pCred = [IntPtr]::Zero`）；其複製之受管機密位元組陣列 `$blob` 於輸出後在 `finally` 區塊以最佳努力原則立即執行 `[Array]::Clear` 歸零。
- **帳號識別碼領域對齊、正規 Unicode 與安全百分比編碼 (F2-B / F3)**：`AccountRegistry` 與 `SecretRef` 共享一致之帳號識別碼領域；於 trim 之前嚴格拒絕 ASCII 控制字元（`U+0000..U+001F`）、`DEL`（`U+007F`）與不合法 UTF-16 孤立代理字元（lone surrogates，一律 Fail-Closed 拒絕，嚴禁使用 `toWellFormed()` 替換為 `U+FFFD` 造成身分別名）；合法領域支援一般空白、反斜線、問號、井字號、引號、合法 Unicode 及輔助平面合法代理對（如 Emoji）；TargetName 路徑元件採決定性百分比編碼（單引號一律編碼為 `%27`，字面 `%` 編碼為 `%25` 防別名，斜線編碼為 `%2F` 防路徑注入）；嚴禁呼叫端提供預先編碼之 TargetName 權威。
- **測試純合成性**：自動化測試一律使用動態合成金鑰，測試完成立即清理刪除；嚴禁在 CI 或測試中使用真實生產機密。
- **真實金鑰配置邊界**：真實 Telegram/LINE/HMAC 憑證配置為管理員於 Agent 對話外部之手動操作，嚴禁將真實金鑰作為 CLI 參數、環境變數或提示詞文字傳入 Agent。

## 12. 檔案系統歸檔例外 (Filesystem Exception)

- ADR-0022 D22 之對話歷史歸檔（Conversation Archive）與 D17 媒體附件（Attachments）為檔案系統資產，**不屬於** SQLite 運作狀態。
- 嚴禁因採用 SQLite 而將二進位大型附件或對話歸檔日誌塞入資料庫。

## 13. Telegram 入站適配器安全契約 (Telegram Inbound Adapter Safety Contract — TG-MVP-10 / R3)

- **呼叫端專用機密 Buffer 擁有權 (Caller-Exclusive Secret Buffer Ownership)**：`SecretProvider.getSecret()` 回傳新配置且呼叫端專用之二進位 Buffer。適配器直接採納該 Buffer，嚴禁為所有權再次建立額外複本；適配器全權負責該 Buffer 之生命週期與歸零。
- **終態歸零清理 (Terminal Zeroization Cleanup)**：Token Buffer 必須在以下所有路徑執行確定性歸零（`buf.fill(0)`）：正常 `stop()`、啟動語法驗證失敗、活躍帳號切換或停用、HTTP 4xx/5xx、Telegram API 終態錯誤（如 409 Conflict、401、403）、存儲庫完整性錯誤（如 CURSOR_REGRESSION、EVENT_IDENTITY_CONFLICT）及背景輪詢致命退出。不容許依賴外部稍後呼叫 `stop()` 才進行清理。
- **活躍帳號四重守衛契約 (Active Account Hot-Switch Guards)**：活躍帳號狀態必須在以下檢查點重複驗證（通道 telegram、啟用中且與啟動帳號 ID 相符）：(1) 每次發送 HTTP 請求前；(2) 傳輸回應到達後、評估狀態碼或重試前；(3) 等待解析回應本體後、排程重試或攝取前；(4) 傳輸例外發生後、排程重試或退避前。若不符，立即終態中止、歸零金鑰，記錄 `ACTIVE_ACCOUNT_CHANGED`，嚴禁任何資料庫突變、重試定時器或後續請求。
- **嚴格重試白名單 (Strict Retry Allowlist)**：僅允許因網路傳輸拒絕（適配器仍在運行中）、客戶端逾時、HTTP 5xx、非預期畸形 JSON、Telegram `error_code >= 500`、以及 429 具備合法 `retry_after` 進行重試。嚴禁基於 `err.message.includes(...)` 字串匹配授權重試。所有存儲庫錯誤、4xx 錯誤及未知錯誤一律終態失敗關閉。
- **固定端點與安全常數 (Fixed Endpoint & Safety Constants)**：Telegram API 端點固化為 `https://api.telegram.org`，輪詢逾時固定為 30 秒、客戶端逾時固定為 40 秒、跨週重置門檻固定為 604,800,000 毫秒（7 天）。建構子嚴禁接收外部覆寫選項。
- **嚴格 Token 結構語法 (Strict Token Grammar)**：在任何字串轉換前必須進行位元組層級語法驗證（`^[0-9]+:[A-Za-z0-9_-]+$`）。錯誤診斷僅輸出穩定代碼 `INVALID_TELEGRAM_TOKEN_SYNTAX`，絕不暴露壞位元組、索引位移或部分 Token。
- **有效 Update ID 畸形負載防護 (Malformed Valid Update Handling)**：有效之 `update_id` 但 payload / identity 畸形或不支援時，必須持久化寫入耐久之 `IGNORED` 事件後始得推進游標，防止輪詢毒藥迴圈；無效或非安全整數之 `update_id` 則嚴格保持零突變（Zero Mutation）。

## 14. 本機迴路 Local API v1 契約 (Loopback Local API v1 Contract — TG-MVP-11)

- **本機迴路綁定不變式**：Local API 伺服器嚴格僅監聽字面值 `127.0.0.1:3003`，嚴禁綁定 `0.0.0.0`、`::` 或任何外部介面；不允許自動通訊埠回退。
- **Host / Origin 防護**：`Host` 標頭嚴格比對 `127.0.0.1:3003`，凡帶有 `Origin` 標頭之請求一律拒絕（反跨來源請求 CSRF/DNS Rebinding）。
- **雙階段 HMAC-SHA-256 驗證**：所有已認證請求必須經由共用金鑰驗證 `X-HHAI-Signature`，包含 timestamp 視窗驗證（+/- 30 秒）、nonce 重放快取驗證與實體內文 SHA-256 雜湊驗證。
- **嚴格標頭協定語法 (Strict Protocol Grammar — R1-F4)**：
  - `X-HHAI-Nonce`：恰好 32 個小寫十六進位字元（`^[0-9a-f]{32}$`）。
  - `X-HHAI-Signature`：恰好 64 個小寫十六進位字元（`^[0-9a-f]{64}$`）。
  - `X-HHAI-Session-Id`：恰好 32 個小寫十六進位字元（`^[0-9a-f]{32}$`）。
  - 嚴禁大寫十六進位或任意非十六進位字串。
- **會話 Nonce 簽章後記錄順序 (Session Replay Ordering — R1-F5)**：
  - 會話請求必須先通過實體 socket 綁定、單一業務請求守衛、內文雜湊與 HMAC 簽章驗證。
  - 僅在 HMAC 簽章驗證通過後，始得檢驗並記錄會話 Nonce；無效簽章請求絕不得記錄 Nonce 亦不消耗業務請求次數。
- **內文預先與串流有界防護 (Bounded Body — R1-F3)**：
  - `Content-Length > 65536` 在累積內文前即刻拒絕（413）。
  - 串流接收過程維持即時累積位元組計數，跨越 65536 即刻中斷接收並 Fail-Closed 回傳 413，嚴禁無界累積記憶體。
- **Content-Type 嚴格比對 (Content-Type Validation — R1-F7)**：業務請求必須嚴格為 case-insensitive `application/json`；`application/jsonevil` 或其他型態直接回傳 415。
- **Transfer-Encoding 拒絕**：帶有 `Transfer-Encoding` 之請求直接回傳 501，嚴禁接受分塊傳輸。
- **同連線會話綁定**：TCP 連線握手成功建立之 session 嚴格綁定底層 socket，換連線使用舊 session 即刻拒絕。
- **用戶端回應驗證 (Client Response Protocol Validation — R1-F6)**：`local-api-client` 輸出業務回應至 stdout 前，必須完整驗證 `X-HHAI-Version: 1`、十進位時間戳記、32 碼小寫 hex 會話 ID 與 64 碼小寫 hex 簽章，任何驗證失敗退出碼為 3，嚴禁印出未認證內容。
- **啟動標準錯誤輸出診斷有界化 (Bounded Startup Stderr — R1-F8)**：
  - 設定、路徑驗證或 D-TG11-3 帳號原則失敗輸出 `GATEWAY_CONFIG_ERROR`。
  - 執行期啟動失敗輸出 `GATEWAY_STARTUP_ERROR`。
  - 嚴禁向 stderr 洩漏原始 `err.message`、堆疊追蹤或機敏資訊。
- **初始活躍帳號單一原則 (D-TG11-3 Initial Active Account)**：
  - 啟動時檢驗 `config.accounts.telegram`，僅當啟用帳號數量恰好為 1 時始得建構 `AccountRegistry('telegram')`、登錄帳號並 `setActive()`。
  - 0 個或 2 個以上啟用帳號立即 Fail-Closed，stderr 僅輸出 `GATEWAY_CONFIG_ERROR`；嚴禁依陣列順序或隨機選取；帳號數量異常時嚴禁啟動 Telegram 適配器、綁定 Local API 連線埠或存取金鑰。
- **同步輪詢容量上限**：`POST /v1/poll` 每批最多 50 筆訊息；若既有 claimed 訊息加上請求量超過 50 筆，僅能領取至滿額（`Math.min(limit, 50 - claimedCount)`），杜絕訊息堆積與未回覆洩漏。
- **生命週期關閉契約**：由 `GatewayRuntimeOwner` 管理，關閉時停止 Local API 伺服器接受新連線、停止 Telegram 入站配接器、停止 Local API 伺服器、發起 OutboxWorker 停止、等待 Telegram 出站配接器中止交付並靜止（交付結算後始歸零 Token）、等待 OutboxWorker 完全靜止與狀態持久化、停止備份排程器、最後安全關閉 SQLite 儲存庫。

## 15. 耐久 SQLite 出站佇列與能力感知安全重試 (Durable Outbox & Capability-Aware Safe Retry — TG-MVP-12)

- **資料表結構與不變式**：`outbox` 為 STRICT 資料表，包含 18 個標準欄位（v7 新增 `terminal_reason_code`）：`command_id`（PK）、`client_request_id`（UNIQUE）、`payload_hash`（64 字元 hex）、`platform`、`account_id`、`endpoint_operation`、`recipient`、`logical_reply_target`、`message_type`、`body`、`status`（QUEUED, IN_FLIGHT, ACCEPTED_BY_PLATFORM, UNCERTAIN, FAILED_TERMINAL）、`attempt_count`（INTEGER NOT NULL DEFAULT 0）、`next_attempt_at`（INTEGER）、`external_retry_key`（TEXT）、`external_retry_expires_at`（INTEGER）、`created_at`（INTEGER NOT NULL）、`updated_at`（INTEGER NOT NULL）、`terminal_reason_code`（TEXT）；並具備 `external_retry` 鍵與有效期限成對存在之 CHECK 約束。
- **原子授權出站與回覆推進 (Atomic Authorized Reply)**：`POST /v1/reply` 在同一 SQLite 交易內完成回覆授權驗證、寫入 `outbox`（QUEUED）並將 `inbox` 標記為 `replied`。
- **冪等重放保證 (Idempotent Replay)**：相同 `client_request_id` 與相同 `payload_hash` 重複呼叫為冪等重放（`idempotent_replay: true`），回傳既有 `command_id` 與當前狀態，零重複突變；相同 `client_request_id` 但負載不同時回傳 409 `IDEMPOTENCY_CONFLICT`。
- **平台與受眾權威驗證 (Platform & Recipient Authority — ADR-0025 §12)**：出站平台、帳號與受眾規格由 Gateway 端權威推導與驗證，不信任客戶端自選；目前僅開放已設定之 Telegram 帳號與合規 `tg:<chat_id>:<msg_id>` 回覆對象；缺失或不符回傳 501 `OUTBOUND_TARGET_NOT_READY`。
- **能力感知安全重試策略 (Capability-Aware Safe Retry Policy — ADR-0025 R2)**：出站重試決策為純決定性數學函式，嚴格區分傳輸階段（`NOT_SENT` vs `MAY_HAVE_BEEN_SENT`）。Telegram 缺乏客戶端冪等鍵，`MAY_HAVE_BEEN_SENT` 逾時或不明結果轉為 `UNCERTAIN`，嚴禁盲目重送；LINE 具備官方合法 UUID 且未過期之冪等鍵時允許安全重試。
- **進程崩潰與重啟復原 (Crash Recovery & Non-Idempotent Invariant)**：進程啟動時 `recoverInFlightCommands()` 僅將具備有效未過期官方 UUID 冪等金鑰之指令恢復為 `QUEUED`；Telegram 或無有效冪等鍵之 `IN_FLIGHT` 指令一律轉換為 `UNCERTAIN`，嚴禁無條件復原為 `QUEUED`。
- **狀態枚舉與終態語意**：`ACCEPTED_BY_PLATFORM` 嚴格代表平台收件成功，絕不宣稱為 `DELIVERED_TO_RECIPIENT`；`UNCERTAIN` 代表狀態不明，不自動重試，暴露於 `/v1/status` 與 `/v1/takeover` 供監控與人工處置。

## 16. Telegram 出站文字發送適配器與生產接線 (Telegram Outbound Adapter & Production Wiring — TG-MVP-13)

- **Telegram 出站文字適配器**：`TelegramOutboundAdapter` 作為 `OutboxWorker` 之生產 `deliveryExecutor`，負責發送文字訊息至 Telegram Bot API（`https://api.telegram.org`）。
- **嚴格原生回覆 (Strict Native Reply — D-R3-REPLY-A)**：`logical_reply_target`（`^tg:(-?\d+):(\d+)$`）轉換為 `reply_parameters: { message_id: <parsed_id> }`。禁止 `allow_sending_without_reply`，禁止 `parse_mode`，禁止回退為無回覆發送。
- **429 retry_after 安全政策 (D-R3-A+)**：`retry_after` 必須為安全整數（1..2147483647）。無效/負數/小數/NaN/超出範圍一律判定為 `FAILED_TERMINAL`（`TELEGRAM_RETRY_AFTER_INVALID`），絕不 clamp，絕不盲目重試。
- **全域 24 小時 QUEUED 交付窗口 (D-R3-C1)**：`TELEGRAM_DELIVERY_WINDOW_SEC = 86400`。所有 Telegram QUEUED 指令在 `nowSec > created_at + 86400` 時過期為 `FAILED_TERMINAL`（`TELEGRAM_DELIVERY_WINDOW_EXCEEDED`）。原子 pre-claim 交易防禦在領取下一筆指令前先過期逾時列。
- **預先請求終態錯誤分類**：`ACCOUNT_MISMATCH_PRE_REQUEST` -> `OUTBOUND_ACCOUNT_SWITCH_DISCARDED`（0 次網路呼叫）；`TELEGRAM_SECRET_UNAVAILABLE` 與 `INVALID_TELEGRAM_TOKEN_SYNTAX` 為確定性終態錯誤，零網路發送。
- **傳輸階段與 5xx 不確定性**：僅預請求失敗或 `ENOTFOUND`、`EAI_AGAIN`、`ECONNREFUSED` 判定為 `NOT_SENT`。請求發出後其他例外與 HTTP 5xx 一律判定為 `UNCERTAIN`，嚴禁盲目重試。
- **生命週期排序契約 (Production Wiring Ordering)**：
  啟動：(1) Repository / BackupRuntimeOwner -> (2) TelegramOutboundAdapter -> (3) OutboxWorker -> (4) Local API Server -> (5) TelegramInboundAdapter 最後啟動。
  關閉：TelegramInboundAdapter -> Local API Server -> OutboxWorker (initiate stop) -> TelegramOutboundAdapter (abort & wait settlement & zeroize token) -> OutboxWorker (await full quiescence & persistence) -> Local API HMAC zeroize -> BackupRuntimeOwner / Repository close。
- **終態失敗可查詢性 (Bounded Queryability)**：`/v1/status` 與 `/v1/takeover` 回傳 `failed_terminal_count` 與 `failed_terminal_commands`（最多 50 筆，按 `updated_at DESC, command_id ASC` 排序），嚴禁暴露訊息本體（body/text）、金鑰或機敏資訊。

## 17. 對話歸檔與主題管理運作不變量 (Conversation Archive & Topics — TG-MVP-14)

- **主題管理與目錄結構不變量 (Topic Management & Directory Structure)**：
  - `archive_topic` 資料表為 STRICT 模型，具備 2 組嚴格唯一約束：`UNIQUE(account_id, topic_sequence)` 與 `UNIQUE(account_id, normalized_name)`。欄位包含 `topic_id`（PK AUTOINCREMENT）、`account_id`、`topic_sequence`、`display_name`、`normalized_name`、`account_dir_name`、`topic_dir_name`、`created_at`。
  - 正規化遵循 Unicode NFKC，去除控制字元、折疊連續空白、去除前後空白並轉為小寫；顯示名稱保留原始大小寫；目錄名稱採 `Q<sequence>_<safe-name>` 格式，序號至少 3 位數且零補齊。
  - 帳號目錄名稱採 `TG_<account_label>` 格式（上限 35 字元），全路徑長度受嚴格路徑預算限制（全路徑不得超過 240 字元）。
- **回覆必要綁定主題與端點契約 (Reply Topic Binding & API Surface)**：
  - `POST /v1/reply` 強制要求 `topic_id`（正整數安全整數，fail-closed）；缺失或無效時拒絕請求並回傳 400 `INVALID_ARGUMENT`；非當前帳號所屬主題回傳 404 `TOPIC_NOT_FOUND`。
  - 提供 `POST /v1/topics/list`（分頁查詢帳號主題）與 `POST /v1/topics/create`（冪等建立或取得主題）。
- **硬連結原子發布與暫存目錄語意 (Hard-link Publication & Staging Semantics)**：
  - 歸檔寫入採非同步硬連結發布不變量（`fs.promises.link`）：先將完整 Markdown 檔案寫入同目錄之暫存檔案，再以不可分割之硬連結掛載至目標主題目錄，最後非致命移除暫存檔案；杜絕讀取端觀察到部分寫入或未完成檔案。
  - 啟動階段（Step 4）執行 probeHardLinkCapability 探測 `archiveRoot` 之硬連結支援，不支援時立即 Fail-Closed 終止啟動。
- **協調狀態與 DLP 快照復原語意 (Archive Coordination & Pre-DLP Snapshot Lifecycle)**：
  - `archive_coordination` 記錄歸檔作業生命週期（`PENDING` -> `COMPLETED` / `FAILED`）。
  - 在 `enqueueAuthorizedReply` 與 `applyInboundMessageEdit` 交易當下，將邏輯訊息之最新內容作為 `content_snapshot` 持久化於資料庫。
  - 歸檔成功發布後立即清除 `content_snapshot`（設為 NULL）以落實敏感資料生命週期隔離；發布失敗保留快照供離線診斷，不自動重試（FAILED 不自動 retry，re-drive 機制遞延）。
- **入站編輯增補語意與歷史不回填 (Inbound Edits & Pre-v8 Invariants)**：
  - 已回覆訊息發生 Telegram 編輯時，於同一交易內記錄 `AMENDMENT` 歸檔協調記錄，指向既有 `ORIGINAL` 記錄；ORIGINAL 與 AMENDMENT 均使用正規項目檔名格式 `<entry-sequence>_<summary>_<UTC-time>.md`（序號至少 3 位數，無 999 上限），AMENDMENT 身分由檔案中繼資料與持久化欄位（`record_kind: AMENDMENT`、`original_archive_id`、`source_platform_event_id`）表達，不使用獨立之 `_amendment_<seq>.md` 檔名慣例，且絕不修改已發布之原始問答檔案。
  - 針對 v8 以前產生之歷史已回覆訊息，入站編輯時依循 Pre-v8 不回填規則（no-backfill），不追溯生成未曾存在之原始歸檔。
- **生命週期關閉保護與運作可觀察性 (Lifecycle Stop Guard & Status Observability)**：
  - `GatewayRuntimeOwner` 停止時發起 `ArchiveWorker.stop()`，具備有限等待超時（10 秒）；超時即標記關閉保護（closed guard），嚴禁延遲磁碟完成回呼在儲存庫關閉後進行任何資料庫突變。
  - `/v1/status` 揭露 `archive_failed_count` 與 `archive_failed_records`（最多 50 筆失敗摘要，按 `created_at DESC` 排序，僅含中繼資料，絕不洩漏訊息本文與機敏快照；實碼無 `archive_pending_count`）；`/v1/takeover` 刻意不含任何 archive 欄位。



## 18. TG-MVP-15 pre-E2E 出入站可觀察性契約 (Outbound/Inbound Observability Contract)

- **`POST /v1/status` 唯讀診斷擴充（刻意不加入 `/v1/takeover`）**：
  - `outbox_worker`（固定 7 鍵白名單）：`{ available: true, running, has_delivery_executor, consecutive_failures, last_failure_code, last_failure_at, last_accepted_at }`，或缺省／異常時 fail-closed 回 `{ available: false, reason_code: 'UNAVAILABLE' }`。
  - `telegram_poll`（固定 8 鍵白名單）：`{ available: true, running, backoff_index, terminal_reason, consecutive_errors, last_error_code, last_error_at, last_success_poll_at }`，或 Step 6 完成前／`owner.stop()` 清空 `#telegramAdapter`（`L637`）後／缺省異常時 fail-closed 回 `{ available: false, reason_code: 'UNAVAILABLE' }`。
  - **刻意範圍邊界**：`outbox_worker` 與 `telegram_poll` 僅於 `POST /v1/status` 揭露，**刻意不加入 `POST /v1/takeover`**；第 17 節（L228）與 `ADR-0025`（L487）之 archive 欄位契約已與實碼對齊（`TD-202` 已結案）。
- **與既有 `/v1/status` 持久化欄位分工**：
  - `queued_count`、`uncertain_count`、`uncertain_commands`、`failed_terminal_count`、`failed_terminal_commands`、`archive_failed_count`、`archive_failed_records` 反映資料庫 command/archive ledger 持久化聚合狀態（實碼無 `pending_commands`）。
  - `outbox_worker` 與 `telegram_poll` 反映 runtime worker／adapter 執行迴圈即時健康度與最近一次嘗試結果；`POLICY_DECISION.ACCEPTED_BY_PLATFORM` 歸零 `consecutive_failures` 並更新 `last_accepted_at`（不等於 `DELIVERED_TO_RECIPIENT`）；`RETRY`／`UNCERTAIN`／`FAILED_TERMINAL` 累加 `consecutive_failures`；無指令可領之 idle tick 不改變計數與時間戳。
- **錯誤代碼值正規化與無密鑰保證**：
  - 所有診斷錯誤代碼（`OutboxWorker` `L193`/`L209` 含連同 `attemptContext.error_code` 一併清洗、`TelegramInboundAdapter`、`LocalApiDispatcher`）一律以 `SAFE_ERROR_CODE_RE = /^[A-Z][A-Z0-9_]{0,63}$/` 驗證，不符者降為 `'UNKNOWN_ERROR'`，**嚴禁取用 `err.message`**、bot token、URL 或訊息本文；出站回寫失敗不重送仍由 `outbox-delivery-policy.js` 之 `MAY_HAVE_BEEN_SENT -> UNCERTAIN` 與 Telegram `5xx -> UNCERTAIN` 保證。
- **`GatewayRuntimeOwner` 裝配與停機時序**：
  - Step 5 `dispatcherDeps`（`L508`）以延遲閉包注入 `getOutboxWorkerStats` 與 `getTelegramPollDiagnostics`（Step 6 自行因 `409` 終止時不清空 `#telegramAdapter`，故 `terminal_reason` 可觀測）；呼叫 `owner.stop()` 時依序清空 `#telegramAdapter = null`（`L637`）與 `#outboxWorker = null`（`L669`），停止期間／停止後查詢兩者皆安全降級為 `{ available: false, reason_code: 'UNAVAILABLE' }`。
- **`D-B108-261216` E2E 權杖撤銷**：
  - `TG-MVP-15` live Test Bot E2E 驗收完成後，必須立即於 `@BotFather` 撤銷／輪替測試 Bot token（不得留存可用測試憑證）。

## 19. SEC-03 一鍵安全配置核心與非互動 CLI 契約 (Setup Core & CLI Contract — INC-1)

- **`windows-credential-manager-access.js::createNew` 複製例外正規化**：
  - `utf16leBlob.copy(privateCopy)` 包入 `try/catch`，任何例外（含覆寫 `.copy` 之 `Buffer` 子類別）一律正規化為 `CredentialManagerError('Invalid credential blob encoding', 'SECRET_ENCODING_INVALID')`，不洩漏原始訊息；`finally` 仍獨立歸零 `verifiedUtf8` 與 `privateCopy`。
- **純 Node 配置核心（`core/setup-engine.js`）與非互動 CLI（`bin/setup-cli.js`）**：
  - 僅依受管 inventory 精確目標呼叫 `isPresent`（零列舉、零讀取、零長度／雜湊／前綴）；輪替（`rotateLocalApiHmac`、`rotateTelegramBotToken`）一律先完成新值產生／驗證／UTF-16LE 編碼後始得呼叫 `deleteExact`，若後續 `createNew` 失敗則拋出帶 `state: 'DELETED_NOT_RECREATED'` 之 `SetupEngineError`。
  - 原子寫入（`writeFileAtomic`）以 `flag: 'wx'` 建立同目錄唯一暫存檔、`fsync` 後執行有界 Windows rename 重試（總計 `<= 1000ms`），任一失敗皆恰好清除暫存檔一次並維持原檔不變；`writeSetupConfigAtomic` 須通過全部驗證後才建立四個外部資料根（`local-config-loader.js` 維持 Zero Directory Auto-Create）。
  - `resolveSetupLocations` 偵測同步／OneDrive 重導向（含路徑段與 `OneDrive*` 環境前綴）並要求顯式 `archiveRootChoice`；最終 `archiveRoot`（`desktop`／`local`／`custom`）一律共用 `topic-manager.js::validatePathBudget`（`custom` 額外禁止位於 repo 內或同步資料夾）。
  - 手動 `.cmd` 啟動器採 CRLF 換行與純可列印 ASCII（`0x20–0x7E`＋CRLF），拒絕非 ASCII 與 shell 中繼字元，零登入自啟；剪貼簿清空僅於明確同意時執行，且必回 `historyCleared: false` 與 `CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED`。
  - `setup-cli.js` 嚴禁密鑰旗標出現於 `argv`（大小寫不敏感、涵蓋 `--flag` 與 `--flag=value`），stdin 讀取受限 `MAX_BLOB_SIZE / 2 * 4 + 2`（`5122`）位元組且至多移除結尾單一 `\r\n` 或 `\n`；所有錯誤碼以 `SAFE_ERROR_CODE_RE` 正規化、輸出路徑以 `%LOCALAPPDATA%`／`%USERPROFILE%` 遮蔽。
- **HMAC 輪替重啟邊界**：
  - 現行 core 尚未於啟動期快取讀取 `gateway-local-api-hmac`；日後 Gateway 開始取用 HMAC 時，輪替 HMAC 後**必須重啟 Gateway** 始能生效。
- **INC-2 保留邊界**：
  - 根目錄純 ASCII `setup-gateway.ps1`、UTF-8 繁中資源檔、明確 PS1 ASCII 靜態守衛、`docs/governance/secret-inventory.json` 狀態更新與 Windows live synthetic 整合測試歸屬 `SEC-03 INC-2`。

## 20. SEC-03 一鍵互動入口、PS1 ASCII 守衛與剪貼簿契約 (Setup PS1 & Live Synthetic Contract — INC-2)

- **repo 根目錄純 ASCII 一鍵入口（`setup-gateway.ps1`）**：
  - 置於 repo 根目錄以保留 `runtime/channel-gateway/bin/*.ps1` 三檔封閉集合（`test_windows_gateway_powershell_bridges_have_no_external_cmdlets`）。
  - 標準啟動方式固定為：`powershell.exe -NoProfile -ExecutionPolicy Bypass -File <repo>\setup-gateway.ps1 [參數]`（`M-261220-0805-SO-1 N4`）。
  - 全檔純 7-bit ASCII（`0x09`／`0x0A`／`0x0D`／`0x20–0x7E`）、零 UTF-8 BOM、零 `[char]0x` hex 拼字；所有繁體中文 UI 文案置於 UTF-8 no-BOM `runtime/channel-gateway/setup.zh-TW.json`（因 `batch_runner.py` 要求既有父目錄而置於 `runtime/channel-gateway/`，與原規格 `i18n/` 相比無行為／schema／安全變更），以 `UTF8Encoding($false, $true)`＋`JavaScriptSerializer` 嚴格解析，失敗即 fail-closed。
- **零密鑰命令列、BOM 防護與無受管字串轉碼（`N1`–`N4`）**：
  - `-Action` 採 `[ValidateSet]` 防止前綴誤綁；只要 `$RemainingArgs` 非空即零啟動 Node fail-closed `exit 2`（命中密鑰旗標或 Telegram token 形狀 `^\d{5,}:[A-Za-z0-9_-]{20,}$` 回 `SECRET_IN_ARGV_FORBIDDEN`＋`ROTATE_TOKEN_AND_CLEAR_PSREADLINE_HISTORY`，其餘回 `UNKNOWN_ARGUMENT`）。
  - `SecureString` 一律透過 `SecureStringToBSTR`＋`Marshal.ReadInt16` 讀入 `char[]` 再轉 `byte[]`，`finally` 依序 `ZeroFreeBSTR`／`Array.Clear`；禁止 `PtrToStringBSTR`／`PtrToStringAuto`／`PtrToStringUni`／`NetworkCredential`／`ConvertFrom-SecureString`／`GetNetworkCredential`。
  - `-ReadSecretFromStdin` 上限 `5122` B 並於啟動 Node 前攔截 `EF BB BF` UTF-8 BOM；啟動 Node 前將 `[Console]::InputEncoding` 設為 `UTF8Encoding($false)`（失敗即 `STDIN_ENCODING_UNSAFE` 零啟動 Node），僅以 `StandardInput.BaseStream` 寫入後 `Flush`／`Close` 並於 `finally` 還原。互動模式不改變主控台 code page（僅 `-JsonOutput` 或輸出重導向時暫設 `[Console]::OutputEncoding`，`finally` 還原）。
- **選擇性剪貼簿與 WinRT 歷程清除**：
  - `-ClearClipboard`（預設 `$false`）同意時以 Win32 `OpenClipboard`／`EmptyClipboard`／`CloseClipboard` 清空目前剪貼簿；`-ClearClipboardHistory`（預設 `$false`，互動模式二段式 `Y/N` 同意）嘗試 WinRT `Clipboard.ClearHistory()` 並誠實回報 `historyClearAttempted`／`historyClearResult`（`true`／`false`／`UNAVAILABLE`），且**一律**維持 `historyCleared: false` 與 `CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED`。
- **測試與守衛**：
  - `scripts/tests/test_channel_gateway_core.py::test_gateway_powershell_scripts_are_pure_ascii` 跨平台（`0` skip）掃描 `setup-gateway.ps1` 與 `runtime/channel-gateway/bin/*.ps1` 之純 ASCII／無 BOM／禁 hex 拼字與禁受管字串 API。
  - `test_sec03_setup_gateway_ps1_live_windows_synthetic` 僅於 Windows 執行且僅操作 `syn-<UUID>` 合成帳號（嚴禁觸碰真實 `gateway-local-api-hmac` 或真實帳號）；實機真實權杖配置仍待 USER 執行。


## 21. SEC-04 INC-1 MCP 金鑰啟動隔離核心與讀取橋接契約 (MCP Launcher Core — `N1`–`N3`、`NB1`–`NB2`)

- **讀取橋接擴充精確 Notion target（`D-M1`／`NB2`）**：
  - `bin/windows-credential-manager-read.ps1` L42 `$canonicalTargetPattern` 擴充允許精確字面 `HH.AI_v2/mcp-launcher/v1/notion/api-token`（維持拒絕退役 `jules/api-key`、零外部 cmdlet、單一 `CredFree`、純 7-bit ASCII、無 BOM）。
  - `core/windows-credential-manager-provider.js` 抽出共用 `_readTargetBytes(targetName)` 並新增 `getManagedSecret(ref)`，僅透過封閉 `resolveManagedTarget(ref)` 解析（無 TargetName 覆寫後門；非白名單／退役／多餘欄位一律回 `SecretProviderError('INVALID_SECRET_REFERENCE')` 且零呼叫 bridge）。
- **封閉白名單與最小權限環境隔離（`D-M2`／`D-M3`／`N2`）**：
  - `core/mcp-launcher.js` 僅允許 `['notion', 'github']`；`'jules'`／`'google-jules'` 一律 fail-closed 回 `RETIRED_SERVER_FORBIDDEN`。
  - 子程序環境嚴格取自封閉 31 鍵 `ISOLATED_BASE_ENV_KEYS`（顯式排除 `NODE_OPTIONS`、`GH_*`、`GITHUB_*`、`XDG_CONFIG_HOME` 及所有受管機密鍵）。
  - `gh auth token --hostname github.com` 與 `gh auth status --hostname github.com` 以 `ISOLATED_BASE_ENV_KEYS` 為底僅加 `GH_PROMPT_DISABLED=1` 與 `NO_COLOR=1`（禁止「父環境減 4 鍵」）。
- **Notion 單鍵注入與固定上游版本（`N1`／`N3`）**：
  - Notion 啟動**僅注入 `NOTION_TOKEN`**（不組裝 `OPENAPI_MCP_HEADERS`、不注入 `NOTION_API_TOKEN`、無 `notionVersion` 參數／旗標），改以 `node <npx-cli.js>` `shell: false` 啟動。
  - GitHub 啟動以 `docker run -i --rm -e GITHUB_PERSONAL_ACCESS_TOKEN <image>`（僅變數名進 argv、`shell: false`）。
  - 單一固定常數（已於 `INC-2` 依 `M-261221-1941-SO-1` `N1`／`NB2` 收斂滿足 `>= 7` 天規則）：`PINNED_NOTION_MCP_PACKAGE = '@notionhq/notion-mcp-server@2.6.2'`、`PINNED_NPM_BEFORE = '2026-12-14T00:00:00Z'`、`PINNED_GITHUB_MCP_IMAGE = 'ghcr.io/github/github-mcp-server:v2.3.0@sha256:f8ee4dedc7d5c8cb32854ab91cc92a31c55a8a5510708cf8742e9f9427588ca6'`（升級必走正常審計批次）。
- **傳輸純淨性、訊號轉送與 `INC-2`／`INC-3` 邊界（`D-M6`–`D-M12`／`NB1`）**：
  - `bin/mcp-launcher-cli.js` 之 `launch` 對 `stdout` 零輸出，失敗僅寫單行脫敏 JSON 至 `stderr`；轉送 `SIGINT`、`SIGTERM`、`SIGBREAK` 並於結束時單次移除監聽（Windows 上 `win32 && SIGBREAK` 採無參 `child.kill()`，其餘失敗／回傳 `false` 時 fallback 無參 `child.kill()`，對直接子程序屬 `TerminateProcess` 強制終止而非 POSIX 優雅關閉）；`spec.secretBuf` 於 `spawn()` 後立即 `finally` 歸零。
  - `GEMINI_API_KEY` 無現行 runtime consumer 且永不自動清理（`OWNER_SEC05_DEFERRED`）；`INC-2` 已新增根目錄純 ASCII `setup-mcp.ps1` 與 `mcp-setup.zh-TW.json`（見 §22）；`INC-3` 待 USER 本機確認後改寫 6 過渡區塊、移除 6 個 `CHECK 27` 例外並結案 `SEC-04`。

## 22. SEC-04 INC-2 MCP 互動入口、`npm_config_before`、`NB1` 三層級偵測與 `TD-208`／`TD-209` 首日防護契約

- **依賴樹釘時與 7 天規則（`M-261221-1941-SO-1` `N1`／`NB2`）**：
  - `runtime/channel-gateway/package.json` 與 `package-lock.json` 維持零第三方依賴。
  - `core/mcp-launcher.js` `resolveNotionLaunchSpec` 一律同時注入 `npm_config_ignore_scripts = 'true'` 與 `npm_config_before = PINNED_NPM_BEFORE`（`'2026-12-14T00:00:00Z'`）；`PINNED_NOTION_MCP_PACKAGE` 採滿 11 天之 `'@notionhq/notion-mcp-server@2.6.2'`；`PINNED_GITHUB_MCP_IMAGE` 採滿 27 天之 `'ghcr.io/github/github-mcp-server:v2.3.0@sha256:f8ee4dedc7d5c8cb32854ab91cc92a31c55a8a5510708cf8742e9f9427588ca6'`。
  - 升級 Notion MCP 必須遵守 `新版本發布日 <= PINNED_NPM_BEFORE <= 升級當日減 7 天`，且兩常數於同批一起更新。
  - `runMcpDoctor` 新增唯讀 `npxCache` 檢測（`inspectNpxCacheForNotion`，回報已安裝之主套件與遞移依賴版本並遮蔽路徑；既有 `_npx` 舊快取須由 USER 手動刪除後重裝）。
- **三層級環境變數偵測與 `cleanup-env`（`NB1`）**：
  - `runMcpDoctor` 保留 `legacyEnvPresence`（`process`）並新增 `legacyEnvPresenceByScope`（`process`／`user`／`machine`，值僅為 `'PRESENT' | 'ABSENT' | 'UNKNOWN'`）。
  - `bin/mcp-launcher-cli.js` 於 `doctor` 與 `cleanup-plan` 僅接受白名單 `--user-env-present`／`--machine-env-present`（只含 `ALL_LEGACY_ENV_NAMES` 或 `NONE`，未知鍵回 `INVALID_ARGUMENT` 且零回顯）。
  - `setup-mcp.ps1` `cleanup-env` 無 `-ConfirmCleanup` 一律 `exit 2`／`CLEANUP_CONFIRMATION_REQUIRED`；僅清除 `User` 層級（排除 `GEMINI_API_KEY`），回報 `machinePresentNames`（須由 USER 以系統管理員身分手動處理）與 `restartNotice: 'RESTART_IDE_AND_TERMINALS_REQUIRED'`。
- **repo 根目錄純 ASCII `setup-mcp.ps1` 與首日防護（`TD-208`／`TD-209`）**：
  - 純 7-bit ASCII、零 BOM、零 `[char]0x`、零禁用 SecureString API；繁中 UI 置於 UTF-8 no-BOM `runtime/channel-gateway/mcp-setup.zh-TW.json`。
  - `TD-208`：載入 i18n 與啟動 Node 前同時掃描 `$RemainingArgs` 與已綁定字串參數（如 `-I18nPath`）是否含密鑰旗標或 token 形狀。
  - `TD-209`：`Invoke-McpCli` 採有界 `WriteAsync`／`FlushAsync`／`WaitForExit($TimeoutMs)`（預設 `240000` ms，允許範圍 `1000..600000` ms，`rotate-notion-token` 下限 `150000` ms 先於 i18n／Node 拒絕），逾時執行單次 `taskkill.exe /PID <id> /T /F`（fallback `$proc.Kill()`）並 `Dispose()`，憑證寫入逾時回 `MCP_CLI_TIMEOUT` 附 `state=UNKNOWN` 與 `guidance=RUN_DOCTOR_BEFORE_RETRY`。
  - `scripts/tests/test_channel_gateway_core.py`：`EXPECTED_ALL_PS1_FILES` 擴充至 5 檔（雙入口皆受禁用 SecureString API 守衛）；新增 Windows 專用 `test_sec04_setup_mcp_ps1_guards_and_prefix_live`（零接觸真實 `notion/api-token` 與真實 User／Machine env，含 prefix-sliced `Invoke-McpCli` `N1` BOM 與 `TD-209` 逾時實測）。
  - `setup-gateway.ps1` 之 `TD-208`／`TD-209` 已由 `B117-TD219-GATEWAY-PRE-E2E-FIX-R1-261223` 同步結案（預設 `240000` ms、範圍 `1000..600000` ms、rotate 下限 `150000` ms、有界 `WriteAsync`／`FlushAsync`／`WaitForExit`、憑證寫入逾時 `state=UNKNOWN` 與 `RUN_STATUS_BEFORE_RETRY`，以及 6 個已綁定參數非錨定掃描）。

## 23. SEC-04 INC-3 MCP 總表對齊、`NB1` 快取診斷與結案契約

- **單一權威總表（`N3`）**：`docs/governance/mcp-registry.json` 為全部 MCP server 之唯一狀態與恢復來源（`chrome-devtools-mcp`、`docker`、`github-mcp-server`、`notebooklm`、`notion-mcp-server` 皆為 `SUSPENDED`；`google-jules` 為 `RETIRED`），由 `scripts/tests/test_mcp_registry.py` 驗證必填欄位、不重複 `id`、`credential_ref` 存在性、`ALLOWED_MCP_SERVERS`/`RETIRED_MCP_SERVERS` 對齊與零金鑰形狀。
- **`NB1` 多子目錄診斷（`M-261221-2032-SO-1`）**：`core/mcp-launcher.js` 匯出 `PINNED_NOTION_MCP_VERSION`；`inspectNpxCacheForNotion` 掃描全部 `_npx` 子目錄回報 `entries`（含 `isActivePinnedVersion`），頂層欄位僅反映固定版本項目。
- **固定執行副本紀律（`N3`／`TD-217`）**：未來恢復任一 MCP 或執行 `TG-MVP-15` live E2E 時，一律從 detached `POST-MAIN VERIFIED` 完整 SHA 獨立副本啟動，嚴禁指向 Executor 工作區 W2。
