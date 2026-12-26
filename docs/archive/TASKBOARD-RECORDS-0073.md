# 任務看板批次紀錄封存 0073

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD207-TD213-PROMPT-BRIEF-SWEEP-R1-261225；封存當時 checkpoint：`92bbfa534d218d4de9ab6c61602e14ed25740a62`；看板保留數：5

## 封存紀錄

### B117-SEC04-INC3-MCP-DOCS-C27-CLOSE-R1-261222

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`SEC-04 INC-3` MCP 總表、`CHECK 27` 歸零、`NB1` 修正與 `SEC-04` 結案暨 `f25f254c` 同步（2026-12-22；本批 B117-SEC04-INC3-MCP-DOCS-C27-CLOSE-R1-261222）**：一句話：建立 MCP 總表、清空 CHECK 27 例外並依修訂條件結案 SEC-04。（一）獨立核對前批 `B117-SEC04-INC2-MCP-PS1-E2E-R1-261221`（`main=f25f254c173a83fb035b67a2f1a10c75c9e47051`，Candidate Run `50843102351`、Post-Main Run `50922541367` 雙 job 雙 Node `v24.21.0`/`v26.13.0` 各 `68 passed`、`postmain-verify PASS` `298.653s`）為 `POST-MAIN VERIFIED`；`D6` 推進為 `8/20`（`CAP2=9/20`，本批晉級後計 `10/20`）。（二）依 `SPEC_TABLES R3`（`6CCE9E8B…`）與 `M-261222-0936-SO-1` 完成 `16` 份非治理檔（含 `VERIFIER_TOOLS` 之 `scripts/check_consistency.py`，`D5 eligible=False`、`DSO_SEQ=3/5`）：新增 `docs/governance/mcp-registry.json`（5 個 `SUSPENDED`、1 個 `RETIRED`、無 `ACTIVE`，含 `github-mcp-server` `19` 停用／`47` 總工具與 `TD-215`/`TD-216`/動態 `docker` 恢復前置）及純 Python `test_mcp_registry.py`（`8/8`）；改寫 `docs/mcp-environment-guide.md`、`skills/README.md`、`jules-integration/SKILL.md` 等 6 過渡區塊並清空 `secret-guidance-exceptions.json`；`check_consistency.py` `CHECK 27` 補 `可封存`/零區塊/`NB1` 中英文守衛（掃描 `107` 檔命中 `0`、例外 `0`）；`mcp-launcher.js` `inspectNpxCacheForNotion` 修 `NB1` 多目錄與 `2.6.2` 優先（`16/16`）；`docs/ops/mcp-launcher.md` 補 `2026-12-10T15:30:04.834Z`；更新 `ADR-0027` 附註、環境基線、`SOP_01`、`secret-inventory.json`。（三）`SEC-04` 依修訂條件轉 `已完成`（5 server 停用、3 舊 env 全 `ABSENT`），3 項殘留轉交 `B-114`（舊檔殘留欄位、Notion 未 Refresh、`N2-A` 未建備份檔）；補充 `B-114` `(g)`–`(k)` 與 `B-108` App 註記；前向修訂 `D-SEC-4`；登錄 §5.3 `#37` 並搬移 `1` 則至 `TASKBOARD-RECORDS-0067.md`。新增待辦：TD-214、TD-215、TD-216、TD-217。
````
