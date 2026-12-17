# PR #481 審閱歸檔：開發機測試網年度再平衡進行中步驟不叫人轉帳

- PR：bcup02/trade-alerts #481
- 第 1 輪 head `aff0cb3c68a39db232139cdf4f277c73968d887a`（BLOCK）；第 2 輪 head `b54e57dbbd257fe2170e9deb808a311f8919686a`（PASS）
- base：`159cdf3c2d4a0d79a37f3de20ea8c1cf984656e0`；squash：`c5cee3efc8a3e25fee6dd9dc2850d8eaf063b263`
- CI：run 49945161627（2116 passed）、49951386419（2117 passed）

## 內容
觀察區 `eth-rebalance-dev`：測試網轉不了錢，進行中步驟改為不需人工、不叫人轉帳；停住與正式機照舊。

## BLOCK
- BLOCK-481-01：`notice_for()` 把不可結案又不需人工的結果也寫成「需要你確認」，LINE／Telegram 仍叫人確認。改成「進度通知，不用你處理」，並補走真實 `notify()` 的測試。

## 非阻擋建議（未做）
- NOTE-481-01 通知層測試可再對四個階段參數化；NOTE-481-02 跨年度補充句在開發機仍寫「要不要人工處理由你決定」；NOTE-481-03 文件措辭。

## 教訓
- 改使用者看到的訊息，要測實際送出的文字，不只測中間的結果物件。

## 部署
只換開發機偵測副本的單檔；正式機不用。
