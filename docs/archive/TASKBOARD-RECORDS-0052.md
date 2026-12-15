# 任務看板批次紀錄封存 0052

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD195-AFFECTED-WIN-BUDGET-R1-261215；封存當時 checkpoint：`389bc4a4452e1337802b6f4bfae44fb4e78e2fee`；看板保留數：5

## 封存紀錄

### B117-TD156-TD158-RUNREPORT-GATE-R1-261211

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-156＋TD-158 獨立 RUN-REPORT 閘門（`R1`／`R2`／`Q2`）暨 `fd2e8d8c` 同步與 `D6` 維持凍結（2026-12-11；本批 B117-TD156-TD158-RUNREPORT-GATE-R1-261211）**：一句話：完成獨立 RUN-REPORT 閘門並結案 TD-156 與 TD-158、同步前批且維持 D6 凍結。（一）獨立完成前批 `B117-TD180A-PARITY-TD184-R1-261211`（`main=fd2e8d8c049059bc68939877158791772ad091fa`，Run `48787956525`：`verify` `149993113742` 雙 Node `4119 passed, 28 skipped`＋`13 passed`、`21` tags、`gateway-windows` `149993113251` 各 `61 passed`、`audit_packet` `18/18 MATCH`）`POST-MAIN VERIFIED`，`TD-180` 計次 `1/3`；其 `postmain-verify` 之 `POSTMAIN_REPLY_FAILED` 為 Executor 回覆雜湊轉抄多 `1` 碼，對照 `s1-registry.json` 不屬 `A`／`B`／`D`／`C`／`E`／`F` 任一類（runner 兩階段皆印 `S1 NONE`），不計 S1。（二）依 `M-261211-2202-SO-1` `SPEC 0/0` 納編 `R1`–`R4`／`Q2`：新增獨立 `scripts/run_report_gate.py check`（`delivery_pack.py` 零修改、`eligible=True`），落地 `TD-156` 八項清單，結案 `TD-156`／`TD-158`、新增 `TD-185`。（三）USER `D-D6-261211`：`D6` 維持凍結（實算 `21/20`、`CAP2=3/20`）；搬移 `1` 則至 `TASKBOARD-RECORDS-0046.md`。新增待辦：TD-185。
````
