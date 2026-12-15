# 任務看板批次紀錄封存 0053

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD185-REPLY-SHA-GUARD-R1-261215；封存當時 checkpoint：`a6bb1d70a4ee4c2625ed0e645f7e64d806f699ad`；看板保留數：5

## 封存紀錄

### B117-STATE-S1C028-GDRIVE-D6-R1-261212

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`S1C-028` 登記、`D6` 歸零 `0/20`、`918021d6` 同步（`TD-180` `2/3`）與 `TD-182` 結案（2026-12-12；本批 B117-STATE-S1C028-GDRIVE-D6-R1-261212）**：一句話：登錄S1C-028與D6歸零並同步前批暨結案TD-182與建TD-186至189。（一）獨立同步前批 `B117-TD156-TD158-RUNREPORT-GATE-R1-261211`（`main=918021d6310c14c76995d309e428bd5c69d9fad9`，Run `48904525893`：`verify` `150403860716` 雙 Node `4136/28`＋`13`、`21` tags；`gateway-windows` `150403860430` 各 `61 passed`；`postmain-verify` `7/7`、`audit_packet` `18/18`）`POST-MAIN VERIFIED`，`TD-180` 計次 `2/3`（`docker-verify-all` `571.911s`＋`ci-parity` `0.049s`）。（二）依 `M-261212-2217-SO-1` 與本機 `fsutil hardlink list` 取證登錄 `S1C-028`（`B117-TD161-BARE-RETURNCODE-R1-261212` 獲 `M-261212-1728-SO-1` `0/0` 後於 `preflight` 遭 Google 雲端硬碟 `.tmp.driveupload` 硬連結觸發 `ARTIFACT_PATH_GUARD_FAILED` 暨重跑 `TARGET_EXISTS`），`D6` 依定義先計前批 `22` 再歸零為 `0/20`；登錄 USER `D-GDRIVE-261212=B`（同步範圍不改、執行與重負載前必關 `GoogleDriveFS`），結案 `TD-182`（`BENCH_DIR_REMOVED`/`BENCH_IMAGES_REMOVED`），建 `TD-186`–`TD-189`（`累計 189 項：95/33/61`），搬移 1 則至 `TASKBOARD-RECORDS-0047.md`。新增待辦：TD-186、TD-187、TD-188、TD-189。
````
