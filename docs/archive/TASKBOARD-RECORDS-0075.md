# 任務看板批次紀錄封存 0075

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD221-TD193-PRELOOP-SAFETY-R1-261228；封存當時 checkpoint：`7b1d9fd36ed3009011466695cbd39a9bfc901f1c`；看板保留數：5

## 封存紀錄

### B117-G6-WIN-CI-TESTS-SHARD-R1-261222

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`G6` 第一切片 R3：獨立 Windows 全套 `scripts/tests` 四分片 CI 與 `CHECK 22` 全 workflow 守衛暨 `3bcd3895` 同步（2026-12-22；本批 B117-G6-WIN-CI-TESTS-SHARD-R1-261222）**：一句話：新增獨立 Windows 四分片測試工作流並強化 CHECK 22 全工作流守衛。（一）獨立核對前批 `B117-PREB114-MCP-DOCS-NB14-R1-261222`（`main=3bcd389529d4d993887936ab41d79a8af46b05ef`，Candidate Run `51030873239`、Post-Main Run `51037279065` 雙 job 雙 Node 各 `68 passed`、`postmain-verify PASS` `138.643s`）為 `POST-MAIN VERIFIED`；`D6` 推進為 `10/20`（`CAP2=10/20` 維持）。（二）依 `SPEC_TABLES R1`、`M-261222-1954-SO-1`、`M-261222-2148-SO-1` 與 `M-261222-2301-SO-1` 執行前自查改版 R3（不動 `verify.yml` 與 `gate4_groups.py`；`VERIFIER_TOOLS=['scripts/check_consistency.py']`，`DSO_SEQ=5/5` 完整重跑）：新增 `.github/workflows/windows-full.yml`、`scripts/ci_windows_shard.py`（`B1`/`NB1`）與測試（同 R2 逐位元組不變，`A10`）；擴充 `check_22_ci_supply_chain`（`B2-R`：`raw_line` 比對 `write`/`uses` 且 `uses` 移出 `else:` 分支、頂層 `contents: read` 仍去註解、`S1` 全域禁 `continue-on-error: true`；補 3 測試函式與 `A13`）。（三）`TD-219`（`43a71ecb` 不歸零）排入 `(5.4.4)`；`TD-149` 結案（SHA-256 `9DA85EE829F95888EC0428139354A874AC06B97DBFA994FC10D5652593B9EB21`）轉 `TD-220`（補 `G6-JOB` 快組線索與 Q2 系統負載記錄）；`TD-221`（`NB1`）評估改採標準 YAML 解析器；登錄 §5.3 `#39` 與 `TD-154` 封存 SHA-256 `FE72547049F34280302968F4A153366B08B007F49F07A21DF779D11A3812E80E`，搬移 `1` 則至 `TASKBOARD-RECORDS-0069.md`；`S1C-002`/`004` 維持 `planned`。新增待辦：TD-218、TD-219、TD-220、TD-221。
````
