<!-- 這是副本：由 Aim 的 scripts/sync-rules.sh 從 /Volumes/workspace/Aim/rules/projects.md 產生。不要直接修改；要改請改中央的原檔再同步。 -->

# 子 Project 共同規範

除了全體的 `common.md`，子 Project 的類型規範只讀本檔，不串接中央管理或其他類型的規範。本地 README 保存產品專屬的內容與操作方式。載入驗證用的標記：`AIM_PROJECTS_5c07`。

- 依本地 README 的產品目標、架構、開發與驗證方式工作，沿用現有工具鏈。
- 程式碼、測試、部署設定與產品文件留在本 repo；外部依賴只記必要的介面與資料位置。
- 初始化與架構選型時，在本地 README 或 `DEPLOYMENT.md` 記錄部署路線、選擇理由、執行環境與驗收方式。路線為 `local-compose-tunnel`（部署在這台 Mac mini 的單機容器路線）、`cloud-native` 或 `undecided`。未定時列出影響選型的缺項，不一律容器化。
- 部署交付要對應可追溯的來源與產物版本，附啟動方式、健康與核心功能驗證、secret 的名稱與取得方式、資料持久化與更新／回復說明。準備完成不等於已發布。部署文件不保存憑證內容，也不代表已取得發布授權。
- 被主入口交辦時，完成、失敗或卡住都用交辦訊息裡給的位址執行 `hc send <位址> "<結果>"` 回報，內容包含完成狀態、產物路徑、驗證結果；有 Git 變更時附分支、commit SHA 與 dirty 狀態。
