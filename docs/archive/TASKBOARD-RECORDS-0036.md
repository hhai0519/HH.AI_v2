# 任務看板批次紀錄封存 0036

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD031-POSTMAIN-VERIFY-R1-261205；封存當時 checkpoint：`18bb5b821c786f38b3d7a86d4754ee80ce53101b`；看板保留數：5

## 封存紀錄

### B117-TD157-R1A-GUARDS-DOCKER-R1-261202

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-157 R1a 分段快測＋容器 finally 取檔＋120s 基準守衛、前批 POST-MAIN（D6 5/20）與 23:17 裁示（2026-12-02；本批 B117-TD157-R1A-GUARDS-DOCKER-R1-261202）**：一句話：落地 TD-157 R1a 分段快測、docker finally 取檔與 test-map 120s 守衛。（一）同步前批 B117-TD135-R2-CAPTURE-GATE4-R1-261202（main=670a6c8fbdd91ac55d02a5f48145b4f3a52cf209，parent cb015e948e21bd13d2ffa0675f118d35a0f42d0f，14 檔含 12 作者檔一致，Run 46901425994 verify `143531778373` 雙 Node 各 `3926 passed, 16 skipped`＋`13 passed` `ALL 5 GATES PASSED`、gateway-windows `143531778982` 各 `61 passed`、`audit_packet` `17/17 MATCH`、SO `M-261202-2242-SO-1` 共識）為 POST-MAIN VERIFIED，D6 `4/20→5/20`。（二）登錄 USER 2026-12-02 23:17 裁示（`D-SO-AUTOCHECK-261202` 生效、進度報告紀律、Gate 4 失敗產物擷取、條件式 `SPEC 0/0`）；依 `D-TD157-SPLIT-261202`（`M-261202-2320-SO-1`）合併 R1 開工 `--list` 實測 `548 > 300` 觸發自動保護退回方案 B，於本批 R1a 完成 `scripts/aud_pipeline.py` `(4)` 底線分段（B-2 全庫 4->0 零新增）、`(6)` `_docker_run_isolated` `finally:` `docker cp`＋`base.bundle` 精確 `base_oid` 與旗標轉傳、`(7)` `dso-pack --test-map` 120s 基準守衛（複用 `diff_ast_mutate` ＋Q5 清潔環境）與手冊／3 項頂端快測（20 passed）、6 點消融及雙環境 Base `dso_verify.py`。（三）`TD-157` 維持開放並原文承接 `M-261202-2320-SO-1` B-1 至下一批 R1b，`TD-158` 事項欄不動；搬移 `B117-TD151-DRAFT-PRECHECK-SPEEDUP-R3-261129` 至 `docs/archive/TASKBOARD-RECORDS-0030.md`。新增待辦：無。
````
