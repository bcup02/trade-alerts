# PR #479 審閱歸檔：動能與舊加密的分頁編號登記改「不適用」

- PR：bcup02/trade-alerts #479
- 第 1 輪 head `e4202c382fd7ce3e733be06820ef823d60230fe2`（BLOCK）；第 2 輪 head `b9444a1e54d3155cd46c0da65f5753432f35453f`（PASS）
- base：`5129b9bb12b4fa58930ae8ad2c68e3f557b94c2f`；squash：`f8fd5eb4bbf7b6687b3c3fe7e86b00a099a24472`
- CI：run 49806238475、49806992545（均 2112 passed）

## 內容
`google.sheet_id_registration` 的 momentum、mycrypto 兩格 pending → n/a（兩支已停用封存，原「等改分頁名／拆分頁再改」的條件不會發生）。競賽策略那格不動。頁面不變（停用策略的格子不顯示），不用重發。

## BLOCK
- BLOCK-479-01：動能理由寫「2026-12-13 起不再上線」，該日期是舊加密的決策日，動能沒有紀錄。改成有紀錄的日期：11/06 兩台停用、11/22 研究結案、12/04 封存（tag momentum-v2-final）。

## 教訓
- 兩支策略的理由文字別套同一個日期；每個日期對得到 lifecycle 或 tag 說明才寫。

## 部署
不用部署、不用重發頁面。
