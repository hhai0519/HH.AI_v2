# 任務看板批次紀錄封存 0074

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD200-TD201-AFFECTED-RECEIPT-R1-261227；封存當時 checkpoint：`4de121924f4c88d4c469037b81ce2583397f7922`；看板保留數：5

## 封存紀錄

### B117-PREB114-MCP-DOCS-NB14-R1-261222

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／換機前 MCP 文件與總表測試追補暨 S1／清冊例行維護與 `46d518ed` 同步（2026-12-22；本批 B117-PREB114-MCP-DOCS-NB14-R1-261222）**：一句話：補齊換機前 MCP 文件與總表測試並完成 S1 與清冊例行維護。（一）獨立核對前批 `B117-SEC04-INC3-MCP-DOCS-C27-CLOSE-R1-261222`（`main=46d518edcfe0adbc5c2978ee737002e8d14a9051`，Candidate Run `50979091109`、Post-Main Run `50984398627` 雙 job 雙 Node `v24.21.0`/`v26.13.0` 各 `68 passed`、`postmain-verify PASS` `341.173s`）為 `POST-MAIN VERIFIED`；`D6` 推進為 `9/20`（`CAP2=10/20` 維持）。（二）依 `SPEC_TABLES R2`（`47998BA2…`）與 `M-261222-1429-SO-1` 完成 `6` 份非治理／治理資料檔（零 `VERIFIER_TOOLS`，`DSO_SEQ=4/5`、`D5 eligible=True`）：更新 `antigravity-environment-baseline.md`（L49／§4.8 標歷史快照、L234–L235 停用期不觸發 `STOP production`）與 `mcp-environment-guide.md`（L3／L19–L23 更新為現況 5 server）；`mcp-registry.json` 採納 `R1` 原文重寫第 4 步（先建無金鑰備份、含金鑰停下再編）與第 7 步（失敗即停用還原）；`secret-inventory.json` L91 改為 `contents UNKNOWN`；`test_mcp_registry.py` 檔頭改 `10 negative counterexamples`、補順序斷言與 `ce8`–`ce10`（`11/11`、`0` skip）；`s1-registry.json` 補列 `S1C-030.distinctFrom` 並將 `S1C-002`/`004`/`016` 複核更新至 `2026-12-22`（`stale_7d=0`）。（三）`TODO-LEDGER` 14 筆 `2026-12-31` 開放列依 `TD-108` 尾端追加並改期（`TD-154` `2027-01-05`，`TD-189`/`193`/`152`/`181` `2027-01-31`，餘 9 筆 `2027-02-28`）；登錄 §5.3 `#38`（SO 更換與 USER `2026-12-22 12:27` D5 核准、`TD-193` `PRECOND_CLEAN_REFUSAL` 共識）並搬移 `1` 則至 `TASKBOARD-RECORDS-0068.md`；本批晉級後停於乾淨邊界先辦 `B-114` 換機。新增待辦：無。
````
