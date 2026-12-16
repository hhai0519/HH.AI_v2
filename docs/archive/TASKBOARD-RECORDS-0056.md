# 任務看板批次紀錄封存 0056

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-VERIFIER-L10-L8-TD145-L5-R2-261216；封存當時 checkpoint：`4f14e65b8bdc5f5d31c5f12f183027b16fef9a3b`；看板保留數：5

## 封存紀錄

### B117-S1C029-CI-JOBS-SETTLE-R1-261214

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`S1C-029` 修復（`cmd_ci_status` `/runs` vs `/jobs` 輪詢＋建議 1–6）、`D6` 歸零 `0/20`、`N1`/`N3` 清冊清理暨 `9f40d983` 同步（2026-12-14；本批 B117-S1C029-CI-JOBS-SETTLE-R1-261214）**：一句話：修復cmd_ci_status雙端點最終一致性等待並完成D6歸零與S1C-028轉正暨七天複核。（一）獨立完成前批 `B117-TD161-BARE-RETURNCODE-R2-261213`（`main=9f40d9836b57d70063d301807634eb709ec0a300`，Run `49126811541` `verify` `151120375541` `4160/32`＋`13`／`21` tags、`gateway-windows` `151120375931` 各 `61 passed`，`postmain-verify` `736.53s` `7/7 PASS`、`audit_packet` `18/18 MATCH`）`POST-MAIN VERIFIED`；登錄 USER `2026-12-14 09:01` 直接確認 `22:15` 選 A 與 `22:47` 新任第二意見 D5 核准（`4BF57605…`，`DSO_SEQ=1/5`），並將 `M-261213-1850-SO-1` 更正記為 `0/0＋觀察 3`。依 `D6(二)` 因候選 Run `49116837039` 觸發 `S1C-029` 將 `D6` 歸零 `0/20`（`CAP2=3/20`）。（二）依 `M-261214-0856-SO-1`（`SPEC 0/0`＋建議 1–6）完成 `scripts/verification_primitives.py` Option B 統一 `/runs+/jobs` 迴圈（規則 A 完成失敗立即 `exit 1`；規則 B 未完成 job 或建議 2 `completed` run 空/null `conclusion` 共用預算重試並於逾限回 `exit 2` `CI_JOBS_NOT_SETTLED`；建議 1 `/jobs` 連 3 次 `503` 回 `HTTP_ERROR`；缺 job `None` 仍立即 `exit 1`）與 `scripts/tests/test_verification_primitives.py`（9 新測、`A1`–`A7` 消融與雙環境 Base `dso_verify` 零存活）。（三）完成 `S1C-028` 轉 `fixed`＋實機 `reverse-verify`、`S1C-029` `planned` 登錄、`TD-194` 新增結案（累計 `194` 項：`100/33/61`）、`N3` 12 項 `2026-12-14` 7 天複核（`S1C-023`/`026`/`027` 移除 `followUp`＋建議 4／`S1C-016` 建議 5）、`test_s1_registry.py` 同步（`29` 筆／`E=6`）、`docs/ops/g5-native-preview.md` 工具事實說明（建議 6）與搬移 `1` 則至 `TASKBOARD-RECORDS-0050.md`。新增待辦：TD-194。
````
