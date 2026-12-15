# 任務看板批次紀錄封存 0054

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-STATE-TODO-INVENTORY-R1-261215；封存當時 checkpoint：`38e328fda3fb5e9a8e80a90ccc586294bc0ab39d`；看板保留數：5

## 封存紀錄

### B117-TD188-S1C028-SYNC-GUARD-R1-261213

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`TD-188`（`S1C-028` 根除：`GoogleDriveFS`／`desktop.ini`／hardlink／reparse 守衛＋`FAILURE_CLASSES`）暨 `3ba02f08` 同步（2026-12-13；本批 B117-TD188-S1C028-SYNC-GUARD-R1-261213）**：一句話：建立同步用戶端與工作區衛生守衛並補齊產物失敗分類。（一）獨立完成前批 `B117-STATE-S1C028-GDRIVE-D6-R1-261212` 同 SHA 晉級與 Post-Main 查證：`main=3ba02f087a0fcb9c1f8b109f0755e034f0e3e3c7`（parent `918021d6310c14c76995d309e428bd5c69d9fad9`，`11` 異動檔含 `8` 篇 `docs`＋`test_s1_registry.py`＋`2` 生成檔），candidate Run `49004703204` 與 post-main Run `49018198748`（`verify` `150773245414` SHA `70B36D2F…` `v24.21.0`/`v26.13.0` 各 `4136 passed, 28 skipped`＋`13 passed`＋`21` tags；`gateway-windows` `150773245906` SHA `4B36A3C4…` 各 `61 passed`），`audit_packet` `18/18 MATCH`、`check_consistency` PASS、`S1=NONE`，依法將 `D6` 自 `0/20` 推進至 `1/20`（`CAP2=3/20`）。（二）依 `M-261213-0850-SO-1`（`SPEC 0 阻擋／4 條件`）全文落實 `C1`–`C4` 與次要 `1`–`3`：`scripts/delivery_pack.py`（PRESTART 查 `GoogleDriveFS*` 與 `-ErrorVariable iniErr` `desktop.ini`）、`scripts/batch_runner.py`（`C1` Win32/POSIX 含 `os.getpid()` 正向自檢與 `ERROR_NO_MORE_FILES == 18`；`C2` `os.lstat`／junction 不往下走／`onerror`／`W2_GIT_FSCK_TIMEOUT`／`30.0s` 報告；`C3` `run_all`／`precontrol_start_guard` 寫前乾淨拒絕與中途 `save_control` `S1`＋寫後 `_verify_regular_unlinked_file`；`C4` `FAILURE_CLASSES` 5 條）、`scripts/prompt_intake.py`（寫前拒絕 exit 9 無產物，同 `TASK_ID` 重跑免撞 `TARGET_EXISTS`）、`scripts/reply_check.py`（次級白名單）與 `scripts/tests/test_td188_sync_guard.py`（含真實 Windows `os.link`/`mklink /J`）＋`test_delivery_pack.py`＋`test_batch_runner.py`。（三）補 `docs/governance/s1-registry.json` `S1C-028` `outcomes`（保留 `planned`／`28`），結案 `TD-188`、依 `Q4` 排定晉級後關閉同步順跑 `TD-180` 3/3、不私改 `D6(二)` 並將 `C3` 寫前乾淨拒絕是否免計 S1 列 `D-S1-PRECOND-261213` 待 USER 裁決；搬移 `1` 則至 `TASKBOARD-RECORDS-0048.md`。新增待辦：TD-190、TD-191、TD-192、TD-193。
````
