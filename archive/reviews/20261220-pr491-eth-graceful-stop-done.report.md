# PR #491 審閱歸檔：ETH雙均線組合停止訊號處理改已做

- PR：bcup02/trade-alerts #491；squash `91dcdbb`（base `c155311`）；審閱 AI：ChatGPT；共 3 輪，head 全程 `7b4d507`。
- 第 1 輪 BLOCK：B-491-01 正式機安裝與運行沒有可核對的查證紀錄。程式、引用行號、測試、HTML 都過。
- 第 2 輪 BLOCK：已在 PR 留言補紀錄，但審閱端算不出檔案 SHA-256。
- 第 3 輪 PASS：改附 Git blob SHA（A1 上 `git hash-object`），與 GitHub tree 直接比對 3/3 相同。CI run 50640097237，2120 passed。
- 教訓：登記冊改「已做」的 PR，開的時候就在 PR 貼正式機唯讀查證紀錄（已安裝檔案的 Git blob SHA、生效單元屬性、安裝後首輪日誌）。
- 部署：純登記冊，不部署。
