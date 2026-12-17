# Pillars Network

[English](README.md) · **简体中文**

通过 PublicEdge 管理入口和 DNS，用 Among 连接跨集群服务，用 Advanced Fabric 查看节点与流量。

[打开安装中心](https://pillars-infra.github.io/network-gitops/zh.html) · [下载配置示例](site/management.example.json) · [交付与状态](docs/delivery.zh.md)

安装程序在客户环境运行。日常操作使用各产品的 API。定时检查只读取状态，安装或升级需要明确的目标版本和客户授权。

[版本与证明](https://github.com/pillars-infra/network-gitops/releases) · [Wiki](https://github.com/pillars-infra/network-gitops/wiki) · [讨论](https://github.com/pillars-infra/network-gitops/discussions)

## 客户部署

| 客户 | 最近一次成功的原生应用 | 用量 |
| --- | --- | --- |
| RE8CH | [![RE8CH 原生回执](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-native.json)](https://pillars-infra.github.io/network-gitops/zh.html) | [![RE8CH 用量](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fre8ch-usage.json)](customers/USAGE.md) |
| Atlantic | [![Atlantic 原生回执](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-native.json)](https://pillars-infra.github.io/network-gitops/zh.html) | [![Atlantic 用量](https://img.shields.io/endpoint?url=https%3A%2F%2Fpillars-infra.github.io%2Fnetwork-gitops%2Fcustomer-status%2Fatlantic-usage.json)](customers/USAGE.md) |

“原生”一列记录最近一次成功的应用，不代表之后的尝试结果或当前工作负载健康。公开的只有[声明过的粗粒度用量摘要](customers/USAGE.md)。客户清单见 [`customers/customers.json`](customers/customers.json)。

[长期产品建设与外部接入验收指标](docs/hybrid-acceptance.zh.md)
