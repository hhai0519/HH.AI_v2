# 任務看板批次紀錄封存 0049

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD161-BARE-RETURNCODE-R2-261213；封存當時 checkpoint：`eb1a2a9fbd082c7c26fd6d4d769ffa4c69c75aa1`；看板保留數：5

## 封存紀錄

### B117-TD177A-DOCKER-SANDBOX-R1-261208

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-177a Docker Phase 3 Option A 硬體隔離沙盒與映像配方建置及 `f6d50811` 同步（`C1`–`C3`/`S1`–`S3`）（2026-12-08；本批 B117-TD177A-DOCKER-SANDBOX-R1-261208）**：一句話：實機建置驗證映像與 Option A 隔離沙盒核心並完成管線遷移及狀態同步。（一）獨立完成前批 `B117-AUD261208-TAKEOVER-STATE-R1-261208`（`main=f6d50811680ad95cbf9a4c5e248de72dbdb31450`，Post-Main Run `48034453571`：`verify` `147367523641` 雙 Node `4092 passed, 28 skipped`＋`13 passed` `ALL 5 GATES PASSED`、`gateway-windows` `147367524060` 各 `61 passed`、`postmain-verify` `7/7 PASS` `34.015s`、`audit_packet` `18/18 MATCH`）`POST-MAIN VERIFIED`（D6 `17/20->18/20`、`CAP2=3/20`、結束 §13.1 過渡期）。（二）依 `M-261208-1830-SO-1` 條件式 `SPEC 0/0` 與實測 `554 > 300` 自動拆批（`TD-177a` `269 <= 300` 突變）實機建置 `hhai-verify-runner:v1`（`sha256:7c8df7a39136f37fd34263042baa2544fc863c93474815fbb6da28e9ea0599d9`，寫入 `scripts/verify-runner.Dockerfile`＋`scripts/verify-runner-image-manifest.json` 含 `C2(b)` 雙 Node `.tar.xz` SHA-256＋`S2` 套件清單＋無 `uv`）、新增 `scripts/docker_verify.py` Option A 沙盒與 `scripts/tests/test_docker_verify.py`，並遷移 `scripts/aud_pipeline.py`（`_docker_run_isolated`／`_docker_archive_and_run`／`_run_docker_dso_verify`／`_run_host_dso_verify` 共用鎖，`VERIFIER_TOOLS` `45->46` 支）；通過 `11` 點消融、`env-matrix` 與雙環境 Base `dso_verify.py`。（三）餘項（#1–#3、`C4(a)` `HOST_EXECUTOR_BUSY`、#10 `docker-verify-all`）排入 `TD-177b` 第一順位後結案 `TD-177`；依建議將 `TD-184` 併入 `TD-180` 首輪（累計 `184` 項），搬移 `1` 則至 `TASKBOARD-RECORDS-0043.md`。新增待辦：TD-184。
````
