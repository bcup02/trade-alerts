# PR #425 審閱紀錄：事件系統登記 ETH雙均線組合（v0.30.57）

- PR：https://github.com/bcup02/trade-alerts/pull/425
- 送審 head：`56ed71dec3620fada5ae519cc3a46ce643753bc0`；base：`5eb5ad46af54942306a4f96112279f793459d47d`
- squash：`ecd20cd60901bcc130d27fe9a2d8e4eba4c44db8`；tag `v0.30.57`
- CI run 48006495417：1741 passed
- 審閱：ChatGPT，第 1 輪 **PASS**（0 BLOCK），2026-12-08

## 核准範圍

- 允許：合併至 main、建立 v0.30.57 tag。
- 不包含：各策略與 ops-notify 更新版本釘選；任何實機部署。

## 審閱者沒有做的事

沒有重跑測試、反向驗證、`render_guides.py --check`（全量測試以 CI 原始日誌為準；反向驗證 8 項由施工方在本機執行）。

## 不擋合併的建議

1. 補 ETH 原始事件 JSONL 與請求佇列 JSONL 的 schema 直接驗證。
2. `test_trend_meteor_is_accepted_by_the_json_schemas` 改成通用名稱。

## 交接條件（3.6b 起要做）

- 目錄還沒有 ETH 條目前，ETH 的重要事件必須明確帶 `risk_tier`。
- 新增 ETH 條目時一起改：`schemas/fleet-rollout-registry-v1.schema.json`（代碼格式與專案列舉）、登記冊欄位、`sources`、從 `REGISTRY_PENDING_PROJECTS` 移除。
- 登記冊欄位出現後，observation_watch 的登記冊專案對照要加 ETH。
