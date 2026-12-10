# Pillars Network

[English](README.md) · **中文**

[開啟產品安裝中心](https://pillars-infra.github.io/network-gitops/#start) · [設定範例](https://pillars-infra.github.io/network-gitops/#configure) · [工具與 OpenAPI 契約](https://pillars-infra.github.io/network-gitops/#components)

使用你自己的叢集身分與已釘選的 artifact 獨立安裝。
[已驗證候選版的安裝說明](https://github.com/pillars-infra/network-gitops/releases/download/installer-v0.1.0-candidate.6/INSTALL.txt)
提供對應該 release、經過 checksum 驗證的 Linux 安裝指令。產品網站也提供已驗證的原生本機主控台啟動器,
以及不含機密的設定範例。Kubeconfig、SSH 金鑰與私密註冊檔案都留在你自己的機器上;靜態網站從不直接管理叢集。

日常使用的客戶端與 API artifact 留在各自的 repository:
[edgectl / PublicEdge](https://github.com/pillars-infra/public-edge-manager/releases)、
[fabricctl / Advanced Fabric](https://github.com/pillars-infra/advanced-fabrics-core/releases)
與 [among / Among Clusters](https://github.com/pillars-infra/among-clusters/releases)。
RE8CH 是 Pillars 的客戶,使用的是同一套獨立產品。

<!-- gitops-status:start -->
[![Reconcile](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

Badge 只反映最近一次 workflow 的結果,不代表整個網域的健康狀態。請檢查該次執行宣告的範圍、
已接受的 digest、SSA 結果,以及另外記錄的執行期觀測。
<!-- gitops-status:end -->

## 客戶部署

| 客戶 | 最近成功套用 | 使用情況 |
| --- | --- | --- |
| RE8CH | [![RE8CH native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-native.json)](https://pillars-infra.github.io/network-gitops/#customers) | [![RE8CH usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-usage.json)](customers/USAGE.md) |
| Atlantic | [![Atlantic native receipt](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-native.json)](https://pillars-infra.github.io/network-gitops/#customers) | [![Atlantic usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-usage.json)](customers/USAGE.md) |

<details>
<summary>遷移歷史</summary>

| 客戶 | 舊交付 |
| --- | --- |
| RE8CH | [![RE8CH legacy delivery](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-delivery.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml) |
| Atlantic | [![Atlantic legacy delivery](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-delivery.json)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml) |

</details>

「最近成功套用」只記錄最後一次成功的套用,不能據此推斷之後的嘗試結果或目前工作負載的健康狀態。

Atlantic 已獨立驗證 PublicEdge 權威 DNS、其原生管理 API 與 UDP 轉送,包含 CLI 設定以及在原生
reconcile 後設定仍被保留。此範圍內的驗收不代表已具備依健康狀態動態選擇 DNS、共享網域授權或 Fabric 安裝。

客戶宣告於 [`customers/customers.json`](customers/customers.json)。一個專用、需客戶自願開啟的唯讀身分會觀測
實際的原生安裝紀錄,並在記憶體中彙整節點與版本資訊。原生回執帶有編譯時的 release/source 版本與原始成功
reconcile 的小時;收集器重新執行無法刷新舊的成功紀錄,workflow 的 revision 也絕不會冒充已安裝版本。
客戶叢集內不會執行回報 agent 或廠商的 GitHub token,也不需要 RE8CH service-backend。

原生 badge 會區分「近期已套用」、「過期」、「未回報」與「已關閉回報」,但不代表工作負載就緒、流量通過或
所有元件版本都已升級。舊的 Actions 結果(包括 `failing` 與 `manual delivery`)另外列出,不用來定義原生
安裝狀態。[Pages 上的客戶表](https://pillars-infra.github.io/network-gitops/#customers)與組織首頁使用同一份
經過驗證的公開宣告。

只有[已宣告的粗粒度摘要](customers/USAGE.md)會公開。原始紀錄、recipe、精確資源數量、拓撲、身分綁定與精確
事件時間都保持私有。缺少或無效的證據絕不會被當成成功。

除了獨立產品入口之外,這個 repository 也保存 RE8CH 客戶部署的公開意圖。各元件產品的原始碼與發佈資產
仍留在各自的 repository。

## RE8CH 客戶部署

以下規則只適用於 RE8CH 客戶環境,其他客戶不需要 RE8CH。

- `clusters/re8ch` 是正式環境的根目錄。
- GitHub Actions 與有邊界的 cloud SSA executor 是唯一的交付路徑。
- 公開的 Git 只包含 schema、抽象意圖與加密綁定。精確拓撲、端點、身分對應與原始執行期證據保持私有。

## RE8CH 正式交付

經過審查的變更會編譯成確定性的已簽章 artifact。`publish` 產生新的 artifact;`reconcile` 驗證並重播已接受的
digest,不會重新建置。缺少物件、身分變更、併發更新、未宣告的清單項目與不支援的目標綁定一律失敗關閉
(fail closed)。

執行期契約不能寫入 RBAC,也不能 bind、escalate 或 impersonate。Bootstrap、CRD、憑證、hook 與其他受保護
物件屬於另外的平台權限。SSA 結果只證明交付已執行,不代表網路可達;驗收需要獨立的真實消費端探測,
以私有證據記錄,並附上去識別化的公開聲明。

## 證據與脈絡

公開證據遵循共用的
[隱私契約](https://github.com/re8ch/service-backend/blob/main/contracts/public-evidence-privacy/README.md)。
只有粗粒度的已簽章聲明與隨機化承諾會公開。私有見證保存在
[Networking GitOps Observations Project](https://github.com/orgs/pillars-infra/projects/1)
或經核准的證據系統中。

目前的入口(英文文件):

- [Cloud-bound 交付](docs/cloud-bound-target-delivery.md)
- [PodCIDR 所有權](docs/podcidr-owned-prefix-reconciliation.md)
- [PublicEdge 權威准入](operations/publicedge-authority-admission.md)
- [GeoIP 契約](operations/geoip/README.md)
- [跨組織脈絡](docs/CROSS-ORGANIZATION-CONTEXT.md)
- [動態工具](docs/RE8CH-TOOLS.md)
