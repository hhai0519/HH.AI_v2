# 任務看板批次紀錄封存 0033

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-AUD261204-TAKEOVER-STATE-R1-261204；封存當時 checkpoint：`b872ce8c2c48ee9fe99ce324a19f4dbe15358b18`；看板保留數：5

## 封存紀錄

### B117-TD124-COLOR-ISOLATION-R1-261201

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-124 驗證器色彩／環境隔離修復與前批 TD-123-B POST-MAIN 同步（2026-12-01；本批 B117-TD124-COLOR-ISOLATION-R1-261201）**：一句話：修復 audit_packet 與 shared_primitives 色彩環境隔離缺陷並補強 TD-158。（一）同步前批 B117-STATE-TD123-B-M1M4-R1-261201（main=d97ef8bc5d7b6ee5cc02d72a5ea98a0e5385394a，parent 1aeae379a3b01c13ba117a0eecd1b86df6030f94，10 檔，Run 46628694548 verify `142577169206` 雙 Node 各 `3880 passed, 16 skipped`＋`13 passed` `ALL 5 GATES PASSED`、gateway-windows `142577168917` 雙 Node 各 `61 passed`；`audit_packet` `17/17 MATCH`；第二意見 `M-261201-1900-SO-1` 共識）為 POST-MAIN VERIFIED，D6 推進 `1/20→2/20`。（二）依 M-261201-1915-AUD-1 `SPEC_TABLES` 與第二意見 `M-261201-1917-SO-1`（Q1–Q5 共識及 B-1／B-2 個別突變可殺要求）修補 `scripts/audit_packet.py`（抽出 `_scrub_child_env` 大小寫無關剔除 `GIT_*`、`FORCE_COLOR`、`PY_COLORS`、`CLICOLOR`、`CLICOLOR_FORCE`、`PYTEST_ADDOPTS` 且不主動注入 `NO_COLOR`，並於 `Packet.checks` 尾端傳入 `--color=no`）與 `scripts/tests/test_shared_primitives.py`（`eval_in_node` 改用 `_node_env()` 剔除色彩變數＋設 `NODE_DISABLE_COLORS=1`＋指定 `encoding="utf-8"`），並於 `scripts/tests/test_audit_packet.py` 置頂新增 `_scrub_child_env` 大小寫／`NO_COLOR` 測試、B-1（`focused['pytest_args']` 含 `--color=yes`）、B-2（`PYTEST_ADDOPTS='-k no_such_test'`）與 7 種色彩環境參數化回歸測試。（三）於 Base `d97ef8bc` 完成第①關、4 環境矩陣（`CLEAN`／`CI=true`／`FORCE_COLOR=1`／`PY_COLORS=1` 全過）與 Windows＋離線 Docker Linux `2-CPU` 雙環境 Base `dso_verify.py`（`0 SURVIVED`、`0 caught_timeout`、`canonical_sha256` 一致）。（四）結案 `TD-124`，依 `TD-108` 尾端追加 `TD-156` 與 `TD-158`（依 `M-261201-1900-SO-1` §2／Q5 恢復超過 2 小時無 `RUN-REPORT` 判 `FAIL` 同時保留提醒），搬移 `B117-STATE-TD142-ORDER-R1-261127` 至 `docs/archive/TASKBOARD-RECORDS-0027.md`。新增待辦：無。
````
