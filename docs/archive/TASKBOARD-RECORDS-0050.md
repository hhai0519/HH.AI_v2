# 任務看板批次紀錄封存 0050

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-S1C029-CI-JOBS-SETTLE-R1-261214；封存當時 checkpoint：`9f40d9836b57d70063d301807634eb709ec0a300`；看板保留數：5

## 封存紀錄

### B117-TD177B-DOCKER-GUARD-MATRIX-R1-261211

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-177b Docker 容器守護（#1–#3）、C4(a) 防衝突與 docker-verify-all（`C1`／`R1`／`R2`）暨 `47a2877c` 同步與 `TD-177` 結案（2026-12-11；本批 B117-TD177B-DOCKER-GUARD-MATRIX-R1-261211）**：一句話：完成 Docker 容器守護與全關實機對齊並結案相關待辦及同步前批。（一）獨立完成前批 `B117-TD177A-DOCKER-SANDBOX-R1-261208`（`main=47a2877c7843b9c9879c03038105e021dc101d50`，Run `48138698117`：`verify` `147734077216` 雙 Node `4101 passed, 28 skipped`＋`13 passed` `ALL 5 GATES PASSED`、`gateway-windows` `147734076867` 各 `61 passed`、`postmain-verify` `7/7 PASS` `139.235s`、`audit_packet` `18/18 MATCH`）`POST-MAIN VERIFIED`（D6 `18/20->19/20`、`CAP2=3/20`）；C4(b) 程序規則合規聲明：`TD-177a` 執行與晉級期間審查官端零並發 Docker／本機重型驗證。（二）依 `M-261211-0907-SO-1` 條件式 `SPEC 0/0` 納編 `C1`（先 `#2` 清掃後 `#1` 判忙）與 `R2`（`pytest_summary`），並納入 `M-261208-2056-SO-1` `NB#1`/`NB#2`/`OBS#1`，完成 `#1`–`#3`、`C4(a)` `HOST_EXECUTOR_BUSY`、`#10` `docker-verify-all`（不設 `TMPDIR`）、`9` 點消融（`9/9 KILLED`）、實機雙 Node `v24.21.0`/`v26.13.0` 全關（Base `4100/29+13=4129` 對齊 `48138698117` `4101/28`，僅差無 `uv` `1` skip）與雙環境 Base `47a2877c` `dso_verify.py`（`269<=300` 零存活）。（三）結案 `TD-177`、`TD-180` 補記 `uv` 基準差異、`R1` 補記 `TD-181`、`/etc/passwd` 補記 `TD-183`（累計 `184` 項：結案 `91`、承接 `33`、開放 `60`），`NEXT_SLICE` 推至 `TD-180（首批併入 TD-184）`，搬移 `1` 則至 `TASKBOARD-RECORDS-0044.md`。新增待辦：無。
````
