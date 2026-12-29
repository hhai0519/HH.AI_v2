# 任務看板批次紀錄封存 0078

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD232-NB30-LOOP-GATE-R1-261229；封存當時 checkpoint：`c9d8844140cc299e350e73066f5d3c55d0adbc87`；看板保留數：5

## 封存紀錄

### B117-TD211-TD212-MUTATE-OOM-ANNOT-R1-261225

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`TD-211`＋`TD-212` 突變防 OOM 與預算守衛、`N2` 註記暨 `a698f2dd` 同步與 `S1C-031`/`032` 閉環（2026-12-25；本批 B117-TD211-TD212-MUTATE-OOM-ANNOT-R1-261225）**：一句話：完成突變防 OOM 與預算守衛、N2 註記及雙 S1 閉環。（一）獨立核對前批 `B117-G6-SLICE2-WINFULL-S1-AUTO-R1-261224`（`main=a698f2dd49c389c451b8a2c3e06cedf077dbdb95`，Run `51611064235`/`51619092693` 雙 job 雙 Node 各 `72 passed`、`Windows Full Tests` Run `51611064230`/`51619092755` 皆 `4385/4385` `failures=0`、`postmain-verify --require-windows-full WF_PASS`）為 `POST-MAIN VERIFIED`；`D6` 更新為 **`2/20`**（`CAP2=11/20`）。（二）依 `SPEC_TABLES R1`（`043E9FB7…`）與 `M-261225-0103-SO-1`（`B1`–`B5`、`NB1`–`NB5`）完成精確 `25` 路徑（`23` 作者檔＋`2` 生成檔，零 `runtime/**`、零 `.github/workflows/**`；`DSO_SEQ=3/5`、`D5 eligible=false`）。（三）`S1C-031`/`S1C-032` 轉 `fixed`（`fixedCommit=a698f2dd49c389c451b8a2c3e06cedf077dbdb95`），結案 `TD-211`/`212`/`222`/`223`，登錄 §5.3 `#42`，搬移 `1` 則至 `TASKBOARD-RECORDS-0072.md`。新增待辦：無。
````
