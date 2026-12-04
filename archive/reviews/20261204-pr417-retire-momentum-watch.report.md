# 審閱歸檔：PR #417 觀察區與登記冊把動能策略標為停用（v0.30.53）

- PR：bcup02/trade-alerts #417
- base：7fb96ce31486e874124191969fc947c237ca12a2（main）
- 審過的 head：30c173797f4200832cb59a3ed30aa0e039fb56d9
- squash：5787ccb4a091a7aa5f9926055887566e1153c602（tag v0.30.53）
- 審閱者：ChatGPT，兩輪（BLOCK → PASS），2026-12-04
- CI：run 47262335696，pytest 1712 passed（base 1722）
- 部署：合併後換開發機偵測單檔、重發兩頁登記冊；不動正式機。

## 各輪

1. head b4b98f3（1706 passed）— BLOCK-417-01：關掉停用策略的維運監控後提醒消失，`check_reminders` 判成「恢復」，並以新的 `:ended` key 通知。
2. head 30c1737（1712 passed）— PASS：停用策略的提醒不再讀入；停用時未恢復的保留為 `stopped` 歷史，不算恢復、單獨不產生結果；與運行中策略並列時留在 key（先前 ack 仍有效）。

## 非阻斷建議（未做）

- 升級回歸測試的 docstring 提到分頁名沿用記錄，但 fixture 沒有建立或執行 `sheet-tab-names`；混合提醒也沒有把 `acked_key` 送進 `run_checks()` 驗 `notice_for()`。
- `ended` 沿用「至少一筆恢復」的聚合語義；單一 ack key 不是每個事件的完整 ack 歷史。

## 教訓

- 讓某個監控目標下線時，要逐一檢查「資料消失」在每個檢查裡會被解讀成什麼（恢復、新事件、缺讀數）。
- 升級前可用偵測程式目前的實際狀態唯讀預演新版本，直接看會不會發新通知。

## 隔離

審閱端未接觸主機、交易所、Google、帳本，未部署。開發端只做唯讀查證與唯讀升級預演。
