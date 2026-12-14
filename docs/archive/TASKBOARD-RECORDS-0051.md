# 任務看板批次紀錄封存 0051

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD190-TD191-AFFECTED-FAST-R1-261214；封存當時 checkpoint：`295c32362f0a2e38b77384cdb53b0f021f1e1184`；看板保留數：5

## 封存紀錄

### B117-TD180A-PARITY-TD184-R1-261211

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-180a Docker-vs-CI 三條機械對齊（`B1`／`C1`／`C2`／`R1`–`R3`）暨 `TD-184` 固定工作區防護與 `4db16b73` 同步（2026-12-11；本批 B117-TD180A-PARITY-TD184-R1-261211）**：一句話：完成 Docker-vs-CI 機械對齊與固定工作區防護並結案 TD-184 及同步前批。（一）獨立完成前批 `B117-TD177B-DOCKER-GUARD-MATRIX-R1-261211`（`main=4db16b736cfcece459534e63aaedf1c4eb8372fa`，Run `48732063669`：`verify` `149803527449` 雙 Node `4110 passed, 28 skipped`＋`13 passed`、`audited-* tag 共 21 個`、`gateway-windows` `149803527730` 各 `61 passed`、`postmain-verify` `7/7 PASS` `126.217s`、`audit_packet` `18/18 MATCH`）`POST-MAIN VERIFIED`（D6 `19/20->20/20` 達 20 批上限待 USER 裁決解凍、`CAP2=3/20`）。（二）依 `M-261211-1546-SO-1` 條件式 `SPEC 0/0` 納編 `B1`/`C1`/`C2`/`R1`/`R3`：`scripts/verify_all.py` 為 `unit_tests` 於 `CI=true`/`HHAI_REPORT_SKIPPED=1` 附加 `SKIP_REPORT_ARGS`（`-rfEs --no-fold-skipped`），更新 `test_gate_output_form.py`/`test_gate4_groups.py`/`gate4_groups.py:196`；`docker_verify.py` 與 `aud_pipeline.py` 完成 `N1` 標籤束與 `DOCKER_VERIFY_ALL_NO_AUDITED_TAGS`/`TAG_MISMATCH`、`C2` nodeid 鍵值、`C1` `ci-parity`（`--ci-head-sha`＋tree OID＋3 條規則）、`R1` `parse_ci_artifacts` UTC 時間戳與 `SKIPPED` 濾除、`TD-184` `delivery_pack.py` 固定工作區與回覆一致（含 `R3(b)`），通過 `10/10` 消融、實機候選雙 Node `docker-verify-all`（`21` tags）與雙環境 Base `4db16b73` `dso_verify.py`（`<=300` 零存活）。（三）結案 `TD-184`、依 `R2`/`C1(d)` 尾端更新 `TD-180`（累計 `184` 項：結案 `92`、承接 `33`、開放 `59`），搬移 `1` 則至 `TASKBOARD-RECORDS-0045.md`。新增待辦：無。
````
