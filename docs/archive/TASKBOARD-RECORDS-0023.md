# 任務看板批次紀錄封存 0023

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-AUD-TAKEOVER-STATE-R1-261128；封存當時 checkpoint：`7203501631ec3b055dfc928f8b7c76a5d91ab4b0`；看板保留數：5

## 封存紀錄

### B117-TD136A-MUTATE-QUALNAME-R1-261126

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-136a 差異突變 qualname 過濾與模組時鐘強化、前批結案與時刻前向更正（2026-11-26；本批 B117-TD136A-MUTATE-QUALNAME-R1-261126）**：一句話：為差異行 AST 突變工具加上函式範圍篩選與安全假時鐘，同時完成前批結案與前向時刻更正。一、前批結案與協定恢復：獨立 Macro PASS／POST-MAIN VERIFIED 前批 B117-AUD-TAKEOVER-STATE-R1-261126（0eb6958687a5b9b3b2cb88ae33c3322bade9eefe，唯一 parent 63547d6de5e51d9b26d07b1accbb886217e12d37，11 路徑含 9/9 作者檔 LF SHA-256 吻合；candidate Run 45730487412 與 post-main Run 45732965083 雙 job 各雙 Node v24.21.0／v26.13.0 全過、10 項隔離檢查 PASS、audit_packet 17/17 MATCH；production 2093.3 秒／第 4 關分組 967.8 秒、promotion 706.7 秒，reply_check PASS）；§13.1 過渡期權威正式結束並恢復一般協定；D6 治理凍結由 7 更新為 8/20（起算不變）；USER 2026-11-26 確認 D-D5-261125=A。補記第 12 個第 4 關樣本（來源：第二意見讀取 USER 本機 site/status/power-log.json 與 overview.json，Dashboard overview-meta.json collector 1.9 errors=[]）：production 08:17:26–08:52:19（ac 2093.3 秒）、PRECOMMIT 區段 08:23:57.7–08:40:36.5（998.8 秒，第 4 關 967.8 秒在內，全程 ac）、晉級 09:01:45–09:13:31（ac 706.7 秒），同屬 2026-11-25 21:52:46 起 ac 區段最低電量 76%（各批當下電量未記錄）。二、前向時刻與措辭更正（CHECK 29 保留歷史列不動；來源註明）：更正 B117-AUD-TAKEOVER-STATE-R1-261126 誤寫前批 B117-TD134-DIFF-AST-MUTATE-R2-261125 時刻與 100%，正值為 production 2026-11-25 20:55:39–21:37:20、PRECOMMIT 區段 21:04:51–21:24:34（ac 160.9 秒／battery 1018.7 秒／unknown 3.4 秒；上批誤記之 160／1020／3 係該 PRECOMMIT 區段紀錄，非僅第 4 關）、晉級 22:12:34–22:25:15（ac 761 秒，該段最低 76% 不記 100%），來源為 HHAI_AUD-GEMINI-261123_HANDOFF-CLUES_261125-2249.md 第 15–16 行、HHAI_SO_HANDOVER-CLUES_261125-2325.md 第 39–41 與 47 行及本機 overview.json／power-log.json；S1C-023 移除無來源之 2400 秒門檻改依 USER 裁定；確立防再發規則：寫入 USER_PROVIDED 數字或時刻一律同列註明來源檔名與位置、不以秒數回推時刻。三、本批程式與測試（TD-136a＋TD-137，D-SO／E24 REQUIRED／E27 適用）：依第二意見 N6 將 TD-136 拆批並於本批實作 scripts/diff_ast_mutate.py（v1.1.0，pure stdlib＋bounded_process）：新增 --qualname（fnmatchcase 大小寫敏感聯集，於全量收集後套用維持 M-<10hex> 無偏移 ID 不變、且於 --max-mutants 與 --test-map 之前過濾；非空 --qualname 零匹配即使原始 diff 0 突變仍 fail-closed 回 exit 2 QUALNAME_UNMATCHED；空白引數回 INVALID_ARGS；--accept 沿用 ACCEPT_STALE_ENTRIES，子集外合法豁免改記 out_of_scope_accepted）；新增 _DEFAULT_MONOTONIC 與 monotonic_fn 注入（TD-137）；scripts/tests/test_diff_ast_mutate.py 以確定性 FakeClock 取代 4 處全域 time.monotonic monkeypatch、新增 AST 守衛斷言僅存單一綁定、並覆蓋全 15 項 exit-2 原因與 --qualname／out_of_scope_accepted；更新 docs/ops/td134-diff-ast-mutate.md。四、搬移與清冊：以 records-apply（keep 5）搬移最舊 1 則（B117-BETA1-S1-REGISTRY-R2-261124）至 docs/archive/TASKBOARD-RECORDS-0017.md（看板維持 6 則）；TD-137 結案、TD-136 尾端納入 TD-136b 非阻擋 #2／#5–#7，累計 137 項（結案 52、承接 41、開放 44），NEXT_SLICE 推向 TD-136b。新增待辦：無。
````
