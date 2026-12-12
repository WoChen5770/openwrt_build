<div align="center">

# ImmortalWrt Build

多机型支持 · 自动构建 · 独立发布

[![Build](https://github.com/WoChen5770/openwrt_build/actions/workflows/build.yml/badge.svg)](https://github.com/WoChen5770/openwrt_build/actions/workflows/build.yml)
[![Release](https://img.shields.io/github/v/release/WoChen5770/openwrt_build?style=flat&color=2563eb)](https://github.com/WoChen5770/openwrt_build/releases)

[下载固件](https://github.com/WoChen5770/openwrt_build/releases) · [在线构建](https://github.com/WoChen5770/openwrt_build/actions/workflows/build.yml) · [自定义配置](#自定义)

</div>

## 选择机型

| 机型 | 特性与插件 | 源码 |
| :--- | :--- | :--- |
| x86-64 | BBR · BIOS / UEFI / VMDK<br>PassWall（Xray-only）· daed / honk · EasyTier · AdGuard Home | [VIKINGYFY / owrt](https://github.com/VIKINGYFY/immortalwrt/tree/owrt) |
| 普联TL-7DR7299 · MT76 | 开源无线 · usteer · BBR / fq<br>PassWall（Xray-only）· daed / honk · EasyTier · AdGuard Home | [VIKINGYFY / owrt](https://github.com/VIKINGYFY/immortalwrt/tree/owrt) |
| 普联TL-7DR7299 · MTK | 闭源无线 · HNAT / WARP · TurboACC / eQoS<br>PassWall（Xray-only）· daed / honk · EasyTier · AdGuard Home | [padavanonly / 6.6-mtwifi](https://github.com/padavanonly/immortalwrt-mt798x-6.6/tree/mt798x-mt799x-6.6-mtwifi) |
| 小米Xiaomi BE6500 | ath12k · PPE · usteer · BBR / fq | [VIKINGYFY / owrt](https://github.com/VIKINGYFY/immortalwrt/tree/owrt) |
| 腾达Tenda BE12 Pro | MT76 · usteer · BBR / fq | [VIKINGYFY / owrt](https://github.com/VIKINGYFY/immortalwrt/tree/owrt) |
| 超级网关S20P · MT76 | 开源无线 · usteer · BBR / fq<br>PassWall（Xray-only）· daed / honk · EasyTier · AdGuard Home | [VIKINGYFY / owrt](https://github.com/VIKINGYFY/immortalwrt/tree/owrt) |
| 超级网关S20P · MTK | 闭源无线 · HNAT / WARP · TurboACC / eQoS<br>PassWall（Xray-only）· daed / honk · EasyTier · AdGuard Home | [chasey-dev / 25.12](https://github.com/chasey-dev/immortalwrt-mt798x-rebase/tree/25.12) |
| 京东云赵云 · JDCloud RE-CS-06 | ath12k · PPE · usteer · BBR / fq<br>PassWall（Xray-only）· daed / honk · EasyTier · AdGuard Home | [VIKINGYFY / owrt](https://github.com/VIKINGYFY/immortalwrt/tree/owrt) |
| 友华Youhua PT1500-H01 2.5G | RTL9617C · 10G PON · 1×2.5G + 3×GE · 无 Wi-Fi<br>PassWall（仅 Xray）· EasyTier | [crysister / master](https://github.com/crysister/rtl9617c-immortalwrt/tree/master) |

> 赵云（构建选项 `jdcloud-re-cs-06`）适配 2G 大分区，使用 LZMA/FIT 内核并保留上游 7 MiB 内核区域与 eMMC 布局，刷入前请确认引导器兼容。

> H01（构建选项 youhua-pt1500-h01）保留上游板级包与设备定义，无内置 Wi-Fi，仍应用项目默认管理地址、主机名、时区、简体中文与 MaoFan 主题。H01 与 H10 镜像不可混刷，recovery.itb 是恢复镜像而非原厂首次刷入包；刷入前请确认板号及 sysupgrade -T 结果。

## 默认设置

| 项目 | 设置 |
| :--- | :--- |
| 管理入口 | `192.168.123.1` · HTTP / HTTPS |
| 管理账号 | `root` · 默认空密码 |
| Wi-Fi | 无线机型：`ImmortalWrt` · 密码 `12345678` · 国家代码 `US` · 5GHz 默认 160MHz（设备支持时）；H01 无内置无线 |
| 组网与漫游 | usteer · 802.11k/v/r |
| 界面 | [MaoFan](https://github.com/huladabang/luci-theme-maofan) 主题与仪表盘（全机型默认）· 采集器 / STUN 默认启用 · 其它机型保留 Vantage / shadcn 可选 · 简体中文 |
| 时区 | Asia/Shanghai |


## 构建与发布

| 项目 | 说明 |
| :--- | :--- |
| 手动构建 | [Run workflow](https://github.com/WoChen5770/openwrt_build/actions/workflows/build.yml) · 单机型或 `all` 并行 |
| 校验模式 | `validate_only=true` 只锁定并检查源码、feeds、插件和 defconfig，不编译、不发布 |
| 自动构建 | 每日北京时间 **03:00** 检查主源码、插件上游或本仓库配置/脚本，有更新才构建 |
| 第三方插件 | 每次构建解析上游分支最新 SHA；同一次构建内锁定，插件更新也会触发自动构建 |
| 缓存加速 | 按兼容组共享 ccache 与 host / 工具链，机型独立 hostpkg；下载文件不缓存 |
| 固件发布 | 同一工作流内默认发布成功机型的 Release；可通过 `publish=false` 关闭 |
| 版本标识 | LuCI 固件版本显示仓库所有者、北京时间（编译开始）；镜像文件名带机型、同一时间和运行编号 |
| 升级页面 | 恢复出厂 / 不保留配置升级后重连默认管理 IP；保留配置升级仍沿用当前地址 |
| 自动清理 | 构建与发布流程结束后自动执行，每日北京时间 **02:30** 兜底；每机型保留 1 个正式 Release，缓存按组 / 机型及类型保留 1 代，每个 workflow 保留最近 3 次运行记录（便于对比构建） |
| 构建诊断 | Actions Summary 展示工具链版本、缓存命中与体积、包级耗时热点；完整 TSV 和日志随 `logs` 附件保留 |


### 工作流

| 入口 | 功能 |
| :--- | :--- |
| [Build firmware](https://github.com/WoChen5770/openwrt_build/actions/workflows/build.yml) | 锁定源码与配置、并行编译、筛选成功产物、校验并发布 Release |
| [Clean old releases, caches and workflow runs](https://github.com/WoChen5770/openwrt_build/actions/workflows/cleanup.yml) | 清理本项目可识别的旧 Release / 标签、缓存和 Actions 运行记录；支持手动预览 |
| [Repository checks](https://github.com/WoChen5770/openwrt_build/actions/workflows/check.yml) | 校验 Python、Shell 和 Actions 语法 |


## 目录结构

```text
.github/workflows/   构建（含发布）、清理与检查三个入口
Config/              独立机型配置和 TOML 设置
Scripts/             构建脚本、插件集成及配套资源
```

## 自定义

<details>
<summary>配置文件与进阶选项</summary>

| 配置文件 | 用途 |
| :--- | :--- |
| `Config/<机型>.txt` | 每机型一份差异配置；target/device 选择在此，上游默认包由 defconfig 展开 |
| [Config/profiles.toml](Config/profiles.toml) | 机型名称、源码、配置路径与真实构建变换 |
| [Config/packages.toml](Config/packages.toml) | 插件源码与适用机型 |
| [Config/firmware-defaults.toml](Config/firmware-defaults.toml) | 网络、主题、时区 |
| [Config/build-settings.toml](Config/build-settings.toml) | 并发、自动构建、保留周期 |

`profiles.toml` 只保存机型名称、主机名、源码、Config 路径及可选的 `patches` / `kernel_config`。target、subtarget 和 device 以机型 Config 中的唯一设备选择为准，不在 TOML 中重复维护。

| 进阶选项 | 说明 |
| :--- | :--- |
| `source_commit` | 单机型锁定上游完整 40 位 SHA |
| Python | 构建脚本需要 3.11+，Actions 已满足 |
| `packages` | 本次构建追加选包，优先级高于配置文件；只能填写 `CONFIG_PACKAGE_name=y/m/n` |
| `Config/PRIVATE.txt` | 可选的最后一层配置，应用到所选机型（`all` 时是全部机型） |
| `Scripts/PRIVATE.sh` | 可选 Bash 钩子，在锁定插件集成之后、默认设置 / QModem 清理之前执行；工作目录为 OpenWrt 源码根目录，可使用 `WRT_PROFILE`、`WRT_TARGET`、`WRT_SUBTARGET` |
| ccache | 暂不设容量上限；严格校验编译器内容，命中统计见 `logs/ccache.log` 与 Actions Summary |
| 下载文件 | 不缓存 `dl`；每次构建通过 `make download` 并行下载，日志见 `logs/download.log` |
| host / 工具链缓存 | 同一源码、target / subtarget 的机型共享；指纹只包含工具链相关源码和配置 |
| hostpkg 缓存 | 独立保存软件包宿主工具，额外校验 feeds、插件、配置与集成脚本 |
| MTK 旧版源码的 Go | 7DR7299 / S20P MTK 的 dae / daed 使用锁定的独立 Go 1.27 工具链；其他软件包继续使用上游 Go |
| MTK 服务 | 7DR7299 与 S20P MTK 的闭源无线版不集成 usteer |

临时选包示例（可多行，也可用字面量 `\n` 分隔）：

```text
CONFIG_PACKAGE_luci-app-samba4=y
CONFIG_PACKAGE_samba4=y
```
</details>

<details>
<summary>首次使用</summary>

| 项目 | 说明 |
| :--- | :--- |
| 默认设置 | 首次使用请修改管理与 Wi-Fi 密码；保留配置升级沿用原有设置 |
| 固件选择 | 核对机型、引导器与分区；S20P / 7DR7299 的 MTK 与 MT76 版不保证100%直接互刷 |

</details>
