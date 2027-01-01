# 審閱歸檔：bcup02/trade-alerts#514 — 觀察區拿掉年度各半調回的重複提醒（f-103、f-111）

- 審閱者：Codex CLI（gpt-6.2-sol，effort medium），使用者 2027-01-01 指定；2 輪，第 2 輪 PASS
- head c6821c44305f7101771bf1767e550dcf02087fd0（base d335a94af6a9883cacf9cd38c56eb6d9879adbd3）；squash 55beb133da902a461558df384bd2b90759c499d9
- CI：run 53096980872，2238 passed
- 部署：只換開發機的觀察區偵測單檔；正式機不用動。

## 第 1 輪退回與處理
`run --only` 會把其他檢查（含已退役的）還沒送到的舊結果送出去 → 部分執行只通知被點名的檢查，也不再把舊狀態合併回來。

## 非阻擋建議（未做）
`run --only ""` 會重查全部卻不通知；定時入口不帶這個參數，沒有處理。

## 第 2 輪報告原文

審閱輪次：第 2 輪

**PR #514 已修正第 1 輪的阻擋問題。** 用 base 實際產生的舊狀態重播後，部分執行會移除退役的 `yearly-rebalance`，且只投遞本輪重查項目的通知。兩個 ETH 檢查重查後都會把當年度 `closed / below_threshold` 改為 `WAITING`。下一個階段仍各通知一次。未發現阻擋合併的問題。

### 審閱身分與即時查核

- **開發者**為送審資料所列的 Claude Code（Opus 5.6）。**審閱者**為業主指定的 Codex CLI，本次獨立執行。送審資料所列的 `gpt-6.2-sol` 型號無法從本次工作階段獨立核實。
- 透過指定的 GitHub 唯讀轉送，於 **2027-01-01 13:53:51** 開始查核，於 **13:55:54** 下結論前複查，時間均為台北時間。兩次均確認 PR 為開啟、非草稿、未合併且可合併，head 為 `c6821c44305f7101771bf1767e550dcf02087fd0`，base 為 `main` 的 `d335a94af6a9883cacf9cd38c56eb6d9879adbd3`。本地 SHA 及三個變更檔的 blob SHA 均與 GitHub 相符。原始 checkout 的 `git status --short` 為空，`git diff --check pr-base...HEAD` 通過。 [PR #514](https://github.com/bcup02/trade-alerts/pull/514)

### 重點查核

1. **退役功能與舊狀態相容性。** `yearly-rebalance` 已從檢查清單移除，`confirm` 和 `--key` 均已由 CLI 拒絕，`Context.confirmed` 與 `confirmed_key` 的程式讀寫也已移除。完整及部分執行都會從狀態排除退役項目。仍在用的項目可帶著舊 `confirmed_key` 讀入，重查後即省略該欄位。部分執行保留其他有效項目的舊結果和投遞計數。重播時，未選中的普通告警保留原狀，下一次完整執行仍會重查並投遞當時仍應通知的結果。既有 `ack`、去重及 LINE／Telegram 備援測試均通過。 [檢查清單與狀態更新](/home/ai001/work/repo/scripts/observation_watch.py:1494) · [通知去重與備援](/home/ai001/work/repo/scripts/observation_watch.py:1550) · [CLI、鎖定與通知範圍](/home/ai001/work/repo/scripts/observation_watch.py:1681)
2. **ETH 的變更限於當年度 `closed / below_threshold`。** 用 base 產生兩台各自的 `observed:2027-closed-below_threshold#1`，涵蓋投遞失敗、已通知未 `ack`、已 `ack` 三種狀態，再分別重播直接完整執行及先執行其他項目的 `--only`，共六種情境。重查後兩台都顯示等待，保留 `first_seen` 與 `visit=1`，清除舊投遞標記和失敗計數，且無通知或人工確認要求。接著轉為 `reducing` 時各以 `2027-reducing#2` 通知一次，停在原階段時不重送。另比對 46 個未受影響的 ETH 輸入，兩版輸出相同，涵蓋其餘結案結果、非當年度結案、進行中、停住及 `idle`。失敗、讀取錯誤與期限判定仍走原分支，相關測試通過。 [階段編號](/home/ai001/work/repo/scripts/observation_watch.py:1395) · [ETH 判定與失敗分支](/home/ai001/work/repo/scripts/observation_watch.py:1438) · [等待狀態與投遞計數](/home/ai001/work/repo/scripts/observation_watch.py:1541)
3. **測試未被改弱。** 刪除的 7 個 pytest 案例全屬退役的 f-103 提醒、登錄或 `confirm`。新增 4 個案例，涵蓋兩台 ETH 的靜默結果、部分執行升級回歸及 f-103 移除。原有 `ack → WAITING → 再進入` 測試改用仍會通知的 `completed`，保留再進入時須再次通知且取得 `#2` 的斷言。差異與本地及 CI 的測試數相符。 [新增測試](/home/ai001/work/repo/tests/test_observation_watch.py:2266) · [重入測試](/home/ai001/work/repo/tests/test_observation_watch.py:2541)

### 測試與 CI

- **本地**在 `/tmp` 分別解出 head 與 base，使用指定唯讀 venv，執行 `PYTHONPATH=src ~/venv/bin/python -m pytest -q -ra tests/test_observation_watch.py tests/test_observation_snapshot.py`。head **461 passed**，base **464 passed**。額外升級重播使用固定時鐘、假讀取器、假發送器及合成的普通告警，透過實際 CLI 讀寫暫存狀態。
- **CI 原始日誌**顯示 run `53096980872`、job `164421073823` 成功，pytest 為 **2238 passed in 20.89s**，無跳過，與 PR 的測試摘要一致。CI checkout 的合併提交為 `bcc435bad48d7f0d9a1ac20f987ebc2866a6e1ad`。其兩個父提交即指定 base 與 head，tree SHA 也與本地 head 相同。前次基線 CI 為 **2241 passed**，少的 3 項全數來自 `test_observation_watch.py`，由 374 降至 371，符合刪 7 加 4。 [本輪 CI 原始日誌](https://github.com/bcup02/trade-alerts/actions/runs/53096980872/job/164421073823) · [基線 CI 原始日誌](https://github.com/bcup02/trade-alerts/actions/runs/52342404112/job/161888870320)

### BLOCK 清單

無。

### 建議清單

- `run --only ""` 在 base 等同完整執行。新版仍重查全部項目，卻會把全部通知濾掉，已用假發送器重現。建議讓執行與通知共用同一個 `--only` 判斷，或在解析時拒絕空字串。這個輸入不含有效檢查 ID，且定時入口不傳 `--only`，列為非阻擋項。 [重查條件](/home/ai001/work/repo/scripts/observation_watch.py:1522) · [通知條件](/home/ai001/work/repo/scripts/observation_watch.py:1713)

### 未驗證事項

- 正式機 `ops-notify #92` 的部署、timer 運行、LINE 實際投遞及部署後首次完整執行，均依送審背景記載。未重查的 ETH 項目仍可能在部分執行的報告中顯示舊確認提示，直到該項重查。這是本輪接受的報告行為。正式機單元的監測範圍及測試網其他結果仍會通知，也依送審條件列為已接受限制。 [報告讀取與呈現](/home/ai001/work/repo/scripts/observation_watch.py:1667)
- 本地只重跑上述兩個模組，全量採用 CI 原始日誌。工作區未提供 SOP 引用的跨 repo 背景文件及本 repo 的 `docs/branch-governance.md`。

**隔離聲明**　審閱與開發者各用獨立對話及記憶。本次只讀取送審工作區及指定的 GitHub 唯讀轉送回應，測試寫入限於 `/tmp`。未接觸營運主機、實機 `/opt`、`/etc`、`/var/lib`、systemd、timer、交易所、Google、真憑證、實機狀態或帳本。未修改、合併或推送 PR，亦未變更任何分支。判定限於受審程式碼，部署驗證未執行。

**受審 head SHA**　`c6821c44305f7101771bf1767e550dcf02087fd0`

審閱PR#514結論：PASS
