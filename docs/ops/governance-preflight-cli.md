# Governance Preflight CLI & Mode Reference (`docs/ops/governance-preflight-cli.md`)

本文件保存 `scripts/governance_preflight.py` 的 CLI 呼叫範例與模式說明（原載於 `.agents/rules/role-boundaries.md` §9.3）。

## 1. Current Prompt Binding 模式

```bash
<PY> scripts/governance_preflight.py --task-id <task-id> --prompt-file .git/<task-id>-prompt.txt
```

- 僅接受安全 ASCII `task-id`（無路徑分隔符、磁碟機代號、空白或 traversal）。
- 僅讀取 repo 內部之 `.git/<task-id>-prompt.txt`；禁止讀取任意外部路徑。
- 驗證 Prompt Manifest、Execution Contract v2 與 `task_id` 三方一致，並檢查 `AUDITOR_SELFCHECK_JSON`（production 批）及全部機械治理規則 PASS。
- 嚴禁用 `--prompt-file -`（stdin）作為 production 授權預檢；stdin 輸入必 fail-fast 報告 `S1 CONTEXT_LOSS`。
- 宏觀審計官產出草案時，得先將草案保存至其 local clone 的 `.git/<task-id>-prompt.txt`，再以 `scripts/validate_prompt_manifest.py --file <path> --require-contract --check-selfcheck --repo .` 與本 CLI 預檢結構與邊界（若已有同名產物先確認屬本批，禁覆寫他批；預檢不給予執行授權）。

## 2. Task Artifact Guard 模式

```bash
<PY> scripts/governance_preflight.py --task-id <task-id> --check-task-artifact <artifact-path>
```

- 先驗證當前任務 prompt 授權（若失效報告 `S1 CONTEXT_LOSS`），再驗證產物路徑合規性（若不合規報告 `S1 TASK_ARTIFACT_SCOPE`）。

## 3. Push 驗證與敏感操作授權模式

- `--verify-push <remote-name> <remote-url>` 為 Git pre-push hook 唯一專用 stdin 模式。
- `--create-main-auth` 與 `--create-delete-auth` 維持單次 exact-SHA / exact-set 授權消耗。
- Bare invocation（無參數）一律 argparse fail-fast 退出碼 2，不讀取 stdin，不阻塞管線。
