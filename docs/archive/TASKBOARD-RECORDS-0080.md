# 任務看板批次紀錄封存 0080

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-FLOWMECH1-S1C033-R2-270101；封存當時 checkpoint：`72fd12135a081c56508519820a6b7f53911d2f9d`；看板保留數：5

## 封存紀錄

### B117-TD200-TD201-AFFECTED-RECEIPT-R1-261227

- 原位置：`docs/TASKBOARD.md` 第 133 行起，共 1 行（封存前）

````text
**B-117／受影響測試必跑收據、`author_tree_oid` 綁定、並行 `winemu` 收據與 `Q3`/`TD-229` 暨 `4de12192` 同步（2026-12-27；本批 B117-TD200-TD201-AFFECTED-RECEIPT-R1-261227）**：一句話：強化受影響測試必跑收據、B1–B4 樹綁定與並行 winemu 收據並同步治理狀態。（一）獨立核對前批 `B117-TD207-TD213-PROMPT-BRIEF-SWEEP-R1-261225`（`main=4de121924f4c88d4c469037b81ce2583397f7922`，Run `51960273187`/`51966789248` 雙 job 雙 Node 各 `72 passed`、`Windows Full Tests` Run `51960273219`/`51966789246` 全綠 `4414/4414`、`postmain-verify --require-windows-full --audit-packet-timeout 1800` `WF_PASS`），`D6` 升 `4/20`、`CAP2` 維持 `11/20`；`2026-12-26 21:09:41` `RUNNER_UPDATED` 停頓判非 S1。（二）依 `SPEC_TABLES R1` `A360115FC478C4D2AC4ADFACD5107489DF7CC51AEAD2EB62F7C4F2C738872519`、`M-261227-0108-SO-1`（`B1`–`B4`/`Q1`–`Q4`/`NB1`–`NB7`）與 `M-261226-2218-SO-1` 完成 `25` 作者檔＋`2` 生成檔共 `27` 路徑（`runner_update=false`、`prompt_brief=true` 首次啟用、`DSO_SEQ=5/5`、`D5 eligible=false`、零 `runtime/**`、零 `.github/workflows/**`、`SOP_00A` 不改）：`affected_tests.py`、`aud_pipeline.py`、`draft_precheck.py`、`batch_sim.py`、`prompt_builder.py`、`gate4_timings.json`（W2 單來源 `88/88`）與 9 測試檔；結案 `TD-199`/`200`/`201`/`229`，修訂 `TD-193`/`205`/`214`/`218`/`221`，`S1C-016` 複核更新至 `2026-12-27`，登錄 §5.3 `#44`（含 `G3` `D-GOV-01` 五欄）並搬移 `RECORDS-0074`。新增待辦：TD-227、TD-228、TD-229、TD-230。
````
