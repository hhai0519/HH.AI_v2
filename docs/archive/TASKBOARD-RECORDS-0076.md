# 任務看板批次紀錄封存 0076

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-AUD261228-TAKEOVER-STATE-R1-261228；封存當時 checkpoint：`2dc2821e589e05e3a00b636867c95db1223930a5`；看板保留數：5

## 封存紀錄

### B117-TD219-GATEWAY-PRE-E2E-FIX-R1-261223

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／Gateway 前置修復小批（`TD-219`/`204`/`208`/`209`/`202`＋`B1`/`NB1`–`NB5`）暨 `5347c91c` 同步與 `S1C-031`/`032` 登記（2026-12-24；本批 B117-TD219-GATEWAY-PRE-E2E-FIX-R1-261223）**：一句話：修復 client SOCKET_MISMATCH 並對齊精靈逾時契約與測試缺口。（一）獨立核對前批 `B117-G6-WIN-CI-TESTS-SHARD-R1-261222`（`main=5347c91c340e81540cc443187664570930681c20`，Candidate Run `51336166942`、Post-Main Run `51346669632` 雙 job 雙 Node 各 `68 passed`、`postmain-verify PASS` `145.436s`）為 `POST-MAIN VERIFIED`；依 USER `2026-12-23 22:40` 決定與 `M-261224-0359-SO-1` 將 `windows-full` Run `51336166964`/`51346669705` 之 4 項失敗正式登記為 `S1C-031`（3 項 `MAX_PATH_EXCEEDED`）與 `S1C-032`（`120000` symlink），`D6` 歸零為 **`0/20`**（`CAP2=10/20` 維持，本批晉級後計 `11/20`），並於 `d8-s1-registry.md` 增訂第七節規則 `a`–`f`。（二）依 `SPEC_TABLES R1`（`1F012EE3…`）、`M-261223-2228-SO-1` 與 `M-261224-0359-SO-1` 完成精確 `20` 路徑（`18` 作者檔＋`2` 生成檔，零 `VERIFIER_TOOLS`，`DSO_SEQ=1/5`、`D5 eligible=True`）：8 個程式／測試／ADR 檔較 R1 逐位元組不變（`local-api-client.js`、`local-api-client-real-http.test.js`、`local-api-dispatcher.test.js`、`telegram-inbound-adapter.test.js`、`setup-gateway.ps1`、`setup-mcp.ps1`、`test_channel_gateway_core.py`、`ADR-0025`）；R2 同步更新 `runtime/channel-gateway/AGENTS.md` L311／L314（`NB1`）。（三）結案 `TD-202`/`204`/`208`/`209`/`219`；更新 `TD-220`（維持開放，Q2 僅測單檔 `test_c9_s1_capture_guard.py` 不呼叫 `run_bounded`）；`NB5` 實測成立登錄 `TD-224`；登錄 §5.3 `#40` 並搬移 `1` 則至 `TASKBOARD-RECORDS-0070.md`。新增待辦：TD-222、TD-223、TD-224、TD-225。
````
