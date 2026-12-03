# HH.AI_v2 Project Handover Router

> **Document Role: Router**
>
> 本文件不擁有規則、狀態或歷史真實內容。
> 本文件只負責導向各領域的權威來源（canonical source）。
> 若本文件與權威來源衝突，以權威來源為準。

---

## 導覽索引 (Navigation Directory)

### 1. 專案使命與核心原則 (Mission & Principles)
- **專案使命與核心三誡律**：[`MISSION.md`](../MISSION.md)
- **決策與協作原則、文件角色與權威層級**：[`PRINCIPLES.md`](../PRINCIPLES.md)

### 2. 宏觀審計官接手導引 (Macro Auditor Control Plane)
- **宏觀審計官控制平面總覽（歷史相容路徑）**：[`.claude/README.md`](../.claude/README.md)
- **當前活躍審計官指派（單一事實來源）**：導航至 [`docs/TASKBOARD.md`](./TASKBOARD.md) 讀取 `**ACTIVE_MACRO_AUDITOR**` 標記
- **Dashboard 與通訊中樞交接報告（非倉庫檔案）**：Dashboard 與通訊中樞的交接報告正本在 USER 本機 `HHAI_Dashboard\app\HANDOVER.md`，不在 repo，只作線索（USER 2026-11-30 09:36 決定）。
- **審計官工作協議與核對規範**：[`.claude/rules/auditor-protocol.md`](../.claude/rules/auditor-protocol.md)
- **宏觀審計官自檢清單**：[`.claude/rules/auditor-selftest.md`](../.claude/rules/auditor-selftest.md)
- **批次執行工具（canonical runner）**：[`scripts/batch_runner.py`](../scripts/batch_runner.py)（固定步驟批次執行）與 [`scripts/prompt_intake.py`](../scripts/prompt_intake.py)（提示詞接收與雜湊核對）；現行用法與限制見各工具檔頭說明及 [`docs/TASKBOARD.md`](./TASKBOARD.md) 相關任務列
- **審查官端提示詞產生工具**：[`scripts/prompt_builder.py`](../scripts/prompt_builder.py)（由批次定義產生 canonical runner 提示詞、作者檔雜湊與啟動文字，並以提示詞驗證器與 governance preflight 檢查；只供審查官使用，Executor 不執行；用法見檔頭說明）
- **審查官端批次模擬工具**：[`scripts/batch_sim.py`](../scripts/batch_sim.py)（交付前在隔離目錄以本機 bare remote 完整模擬 runner 批次與晉級批，含停止狀態重建、負例與 Windows 行為模擬；只供審查官使用，Executor 不執行；用法與平台契約見檔頭說明）
- **審查官端證據包工具**：[`scripts/audit_packet.py`](../scripts/audit_packet.py)（由交付提示詞、候選 SHA 與審查官提供之遠端 ref 與 CI 資料機械產生審查事實包，逐項為 MATCH、CONFLICT 或 MISSING；--preissue 於交付或重新定稿前核對審查官提供之遠端快照中無本批或同一切片之其他分支；只輸出資料、不是裁決，不取代 raw log 親讀；只供審查官使用，Executor 不執行；用法見檔頭說明）

### 3. 執行者接手導引 (Executor / Antigravity Control Plane)
- **全域執行者安全核心與路由**：[`AGENTS.md`](../AGENTS.md)
- **詳細技能架構規範權威**：[`skills/AGENTS.md`](../skills/AGENTS.md)
- **角色分工邊界與最高優先紀律**：[`.agents/rules/role-boundaries.md`](../.agents/rules/role-boundaries.md)
- **提示詞前置檢查規範**：[`.agents/rules/prompt-preflight.md`](../.agents/rules/prompt-preflight.md)
- **Git 操作與版本庫證據通道**：[`.agents/rules/git-and-reporting.md`](../.agents/rules/git-and-reporting.md)
- **執行者規則庫目錄**：[`.agents/rules/`](../.agents/rules/)

### 4. 下一步工作與待辦 (Next Work & Tasks)
- **重構任務看板（唯一的剩餘與下一步工作權威來源）**：[`docs/TASKBOARD.md`](./TASKBOARD.md)
  > 說明：本 Router 不保存待辦清單副本與動態任務值。Fresh Macro Auditor 接手尋找下一步工作，一律導航至 `docs/TASKBOARD.md` 讀取 `**NEXT_WORK**` 指標。

### 5. 目前進度與審計狀態 (Current Progress & Audited Checkpoint)
- **當前與剩餘工作權威（Current / Remaining Work）**：導航至 [`docs/TASKBOARD.md`](./TASKBOARD.md) 讀取 `NEXT_WORK`、`NEXT_SLICE` 與目前任務列。
- **已核對審計檢查點權威（Accepted Checkpoint Authority）**：[`docs/refactor-backlog.md` §5.1](./refactor-backlog.md#51-已核對通過之歷史檢查點)。
- **待審計範圍判定（Pending Macro Audit）**：由 `docs/refactor-backlog.md` §5.1 accepted checkpoint 與實際 Git HEAD 機械衍生比較。
- **待辦隊列指向（Pointer Only）**：`docs/refactor-backlog.md` §5.4 僅作 bounded pointer，不保存 active task queue。
  > 說明：本 Router 不保存動態 commit hash、pending 範圍或暫態狀態。各動態領域依 K4-A 單一寫入點原則由專屬權威維護。

### 6. 作業程序 (Operational SOP)
- **作業程序總索引與執行期邊界**：[`SOP/README.md`](../SOP/README.md)
- **作業程序目錄**：[`SOP/`](../SOP/)

### 7. 技能與能力庫 (Skills & Capabilities)
- **技能架構規範權威**：[`skills/AGENTS.md`](../skills/AGENTS.md)
- **技能總索引與分類導引**：[`skills/README.md`](../skills/README.md)
- **技能庫目錄**：[`skills/`](../skills/)

### 8. 架構決策紀錄 (Architecture Decision Records)
- **架構決策紀錄目錄**：[`docs/adr/`](./adr/)

### 9. 執行證據與審計紀錄 (Execution Evidence & Audit)
- **執行者本地檢查紀錄**：[`docs/EXEC-LOG.md`](./EXEC-LOG.md)
- **宏觀審計紀錄**：[`docs/AUDIT-LOG.md`](./AUDIT-LOG.md)
- **遠端專案健康權威**：GitHub Actions exact-SHA Verify workflow（見 `docs/adr/0020-github-actions-remote-health-authority.md`）

### 10. 歸檔與歷史資料 (Archive & Historical Material)
- **歸檔總索引**：[`docs/ARCHIVE-INDEX.md`](./ARCHIVE-INDEX.md)
- **歷史交接文件歸檔目錄導覽**：[`docs/archive/handover/README.md`](./archive/handover/README.md)
- **舊版完整交接手冊不可變快照（非現行權威）**：[`docs/archive/handover/HANDOVER-pre-router-568209e.md`](./archive/handover/HANDOVER-pre-router-568209e.md)
  > 警告：歸檔快照僅供追溯歷史脈絡與既有設計依據，不具備現行權威，嚴禁直接依其舊指令操作。

### 11. 規範驗證入口 (Canonical Verification)
- **統一規範驗證入口**：[`scripts/verify_all.py`](../scripts/verify_all.py)
