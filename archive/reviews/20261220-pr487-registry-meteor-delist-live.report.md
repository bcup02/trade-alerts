# PR #487 審閱歸檔：流星版下架偵測（f-116）已上正式機

- PR：bcup02/trade-alerts #487
- head `df7ed3ab2f8e90dbd5d8f9c41f561a0da81ea5f8`（第 2 輪 PASS）
- base：`0e8b5abb54525d73dc3c659136f0d617387d235f`；squash：`519ef284739b99c7a4df6f34f4e1eaf30d93c6e1`
- CI：run 50606247131（2120 passed）

## 內容
正式機 2026-12-20 台北 17:02 安裝流星版 67766cf（共用庫 v0.30.70）。`MET.PERP_DELIST_EXIT` 行為格與事件格改「已做」並寫 limit；移除關卡 `meteor-delist`；`sources.trend-meteor` 與錯誤清單行號換到 67766cf。

## 第 1 輪 BLOCK（head `01a1c71126ed78732a0b725524fcb0a161576631`）
- B-487-01：「已做」的限制沒寫新版每日執行單元還沒跑過。修正：兩格 limit 寫明，行為格證據補守衛走下架規劃的路徑，測試加斷言。
- B-487-02：審閱者未完成兩個 HTML 與一處行號的核對（不是缺陷）；複審指向 CI 的重產比對測試後解除。

## 非阻擋觀察（未做）
- 流星版 `src/trend_meteor/guard.py:3` 的 docstring 仍寫守衛「不減碼」，與下架整腿平倉例外不一致。

## 審閱限制
正式機守衛執行紀錄採開發端證據；驗證工具未由審閱者重跑；A1 沒有實際下架平倉案例。

## 部署
本 PR 不部署。流星版本身已在合併前部署。
