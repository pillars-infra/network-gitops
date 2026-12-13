# Pillars Network

[English](README.md) · **简体中文**

通过 PublicEdge 管理入口和 DNS，用 Among 连接跨集群服务，用 Advanced Fabric 查看节点与流量。

[打开安装中心](https://pillars-infra.github.io/network-gitops/zh.html) · [下载配置示例](site/management.example.json) · [交付与状态](docs/delivery.zh.md)

安装程序在客户环境运行。日常操作使用各产品的 API。定时检查只读取状态，安装或升级需要明确的目标版本和客户授权。

[版本与证明](https://github.com/pillars-infra/network-gitops/releases) · [Wiki](https://github.com/pillars-infra/network-gitops/wiki) · [讨论](https://github.com/pillars-infra/network-gitops/discussions)

<!-- gitops-status:start -->
[![Reconcile](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/networking-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/pillars-infra/network-gitops/actions/workflows/validate.yml?query=branch%3Amain)

Badge 只反映最近一次 workflow 的結果,不代表整個網域的健康狀態。請檢查該次執行宣告的範圍、
已接受的 digest、SSA 結果,以及另外記錄的執行期觀測。
<!-- gitops-status:end -->
