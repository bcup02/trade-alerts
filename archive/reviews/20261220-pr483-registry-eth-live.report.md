# PR #483 審閱歸檔：ETH雙均線組合正式機上線後，登記冊改「已做」

- PR：bcup02/trade-alerts #483
- 第 1 輪 head `4dfbf806ff3c60df1720e63d552437d621f5c619`（BLOCK）；第 2 輪 head `e32ef35ec93727b214c648ab78755ad207a0d7fd`（PASS）
- base：`fd57ab2cb395c734f56e31598085279e4a0ef630`；squash：`7700ed5b3a114028bd0e97fa9a4340e700afe0d4`
- CI：run 50575564562（2117 passed）、50589282513（2120 passed）

## 內容
`sources.eth-dual-ema` 換到 bd8e3d6；100 格「已完成、尚未上線」與 3 格「未做」改「已做」。每年再平衡的 22 格維持「已完成、尚未上線」（新關卡 `eth-rebalance-enable`）。

## BLOCK
- B-483-01：11 條 `ETH.REBALANCE_*` 整批登記已做，但正式機沒有 `rebalance.json`，功能沒有啟用。改回「已完成、尚未上線」。
- B-483-02：ETH 測試把「沒有 built 格」寫死，且 limit 守門用 `verified_at` 日期例外可繞過。改成固定 built 集合、守門不看日期、加負向測試。

## 非阻擋
- F-483-01／02 已修（中斷下單恢復證據、兩格補 limit）。
- 未做：F-483-04（223 筆舊新行號對照）、F-483-05（測試裡兩格目前用不到的 limit 例外，可移除）。
- F-483-03 保留限制（Google 分頁登記沒有直接核對接收端）。

## 審閱未涵蓋
部分證據引用沒有逐行核對（state.py、store.py、snapshot.py、ledger.py 等）。

## 教訓
- 策略上線不等於每個子功能啟用：改「已做」前要查每個功能自己的啟用條件（檔案、旗標），不能只看主計時器 active。

## 部署
不部署。
