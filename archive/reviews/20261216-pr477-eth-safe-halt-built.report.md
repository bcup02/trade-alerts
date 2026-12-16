# PR #477 審閱歸檔：登記冊 ETH 統一格式的安全暫停改「已完成、尚未上線」

- PR：bcup02/trade-alerts #477
- head：`9e197f0b56a567f293b80936bb69b4caf0dd88a7`；base：`9c9e3421c6e4c00233992897103d143fca056cc1`
- squash：`fce0b5226db9c1a4ef29ed59b6d959100da0463a`
- 審閱：ChatGPT 1 輪 PASS；CI run 49804625604（2112 passed）

## 內容
`latch.unified_model` 的 ETH 格理由寫「每條線用自己的暫停格式」，但 my-crypto-bot 開發分支 bd8e3d6 已用共用庫格式（state.py:266 Halted.latch → build_safe_halt、state.py:431 狀態檔存共用欄位、exits.py:99 check_confirmation、store.py:182 safe_halt_cleared）。pending 改 built；未完成項 7 → 6。

## 審閱重點與結論
- 舊三欄位格式仍可讀（`_read_halt` 相容讀取），下次存檔才轉成共用格式；審閱者認為不影響 built 的說法，建議（未做）可在證據補一句。
- 解除暫停的 CLI 路徑一定帶確認碼；清除紀錄寫入失敗不會解除暫停。

## 教訓
- 進度頁與登記冊對同一件事寫法不一致時，先讀程式判斷哪邊過時；這次是登記冊理由過時。

## 部署
不用部署；一致性登記冊要重發。
