# 任務看板批次紀錄封存 0079

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD228-TD230-RUNNER-LOOP-B2-R1-261229；封存當時 checkpoint：`c961b137f23722dbc5162f89e829cf346f28e4ee`；看板保留數：5

## 封存紀錄

### B117-TD207-TD213-PROMPT-BRIEF-SWEEP-R1-261225

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／閱讀版提示詞摘要 `prompt_brief`、`TD-213` 清理觀察強化與 `NB1`–`NB3` 修正暨 `92bbfa53` 同步（2026-12-25；本批 B117-TD207-TD213-PROMPT-BRIEF-SWEEP-R1-261225）**：一句話：導入閱讀版提示詞摘要、強化 Job 清理觀察與修正競態測試。（一）獨立核對前批 `B117-TD211-TD212-MUTATE-OOM-ANNOT-R1-261225`（`main=92bbfa534d218d4de9ab6c61602e14ed25740a62`，Run `51764742617`/`51769138860` 雙 job 雙 Node 各 `72 passed`、`Windows Full Tests` Run `51764742596`/`51769138830` 全綠 `4400/4400`、`postmain-verify --require-windows-full --audit-packet-timeout 1800` `WF_PASS`），`D6` 升 `3/20`、`CAP2` 維持 `11/20`。（二）依 `SPEC_TABLES R1` `C826926E…F344`、`M-261225-1855-SO-1`（`B1`/`B2`/`N1`–`N4`）與 `M-261226-1527-SO-1`（R2）完成 `26` 作者檔＋`2` 生成檔共 `28` 路徑（`runner_update=true`、零 `runtime/**`、零 `.github/workflows/**`；因 `B1` 新增 `scripts/production_template.py`，R2 補 3 支既有測試 mock 並併入 `NB1`/`NB2`）：`batch_runner` 新增 `SPEC_FLAGS` `prompt_brief`（`True`/`False`）、`derive_prompt_brief`（含 `NB1` 區塊外原文擷取與缺漏標記拒絕）、`N2` 權威文字與 `step_preflight` 驗檔；`prompt_intake --brief` 採 `N1` 先寫 brief 再寫 prompt 與 `prompt=MISSING`/`brief=...`；`prompt_builder`／`production_template` 實作預設 `True`、`False` 回退理由、`25,000 B`/`300 L` 建置門檻與 `NB2` 原 `Halt` 代碼傳遞；`delivery_pack`／`batch_sim` 嚴格成對檢查；`bounded_process`／測試完成 `TD-213` `NB1`/`NB2` 與 `N3` 無 bool 相容；`NB1` 補 `sleep(0.3)` 與文件註記；`NB3` 更新 `TASKBOARD (5.4.8)` 與 `g5-run-protocol`；結案 `TD-207`/`TD-213`、登錄 §5.3 `#43` 並搬移 `RECORDS-0073`。（三）下一批啟用 `prompt_brief=True` 後依 `N4` 實測讀檔次數。新增待辦：無。
````
