<div align="center">

# ImmortalWrt Build

多机型固件自动构建 · 独立发布

[下载固件](https://github.com/WoChen5770/openwrt_build/releases) · [在线构建](https://github.com/WoChen5770/openwrt_build/actions/workflows/build.yml) · [仓库检查](https://github.com/WoChen5770/openwrt_build/actions/workflows/check.yml)

</div>

## 机型

| 机型 | 特性 | 源码 |
| :--- | :--- | :--- |
| x86-64 | BBR · BIOS / UEFI / VMDK · PassWall（Xray）· daed / honk · EasyTier · AdGuard Home | [VIKINGYFY/owrt][viking] |
| TL-7DR7299 · MT76 | 开源无线 · usteer · BBR / fq · PassWall（Xray）· daed / honk · EasyTier · AdGuard Home | [VIKINGYFY/owrt][viking] |
| TL-7DR7299 · MTK | 闭源无线 · HNAT / WARP · TurboACC / eQoS · PassWall（Xray）· daed / honk · EasyTier · AdGuard Home | [padavanonly/6.6][padavan] |
| Xiaomi BE6500 | ath12k · PPE · usteer · BBR / fq | [VIKINGYFY/owrt][viking] |
| Tenda BE12 Pro | MT76 · usteer · BBR / fq | [VIKINGYFY/owrt][viking] |
| S20P · MT76 | 开源无线 · usteer · BBR / fq · PassWall（Xray）· daed / honk · EasyTier · AdGuard Home | [VIKINGYFY/owrt][viking] |
| S20P · MTK | 闭源无线 · HNAT / WARP · TurboACC / eQoS · PassWall（Xray）· daed / honk · EasyTier · AdGuard Home | [chasey-dev/25.12][chasey] |
| JDCloud RE-CS-06 | ath12k · PPE · usteer · BBR / fq · PassWall（Xray）· daed / honk · EasyTier · AdGuard Home · LZMA / FIT | [VIKINGYFY/owrt][viking] |
| Youhua PT1500-H01 | RTL9617C · 10G PON · 1×2.5G + 3×GE · 无 Wi-Fi · ONU / PE 管理 · PassWall（Xray）· daed / honk · EasyTier · AdGuard Home | [crysister/rtl9617c][rtl] |
| ZTE ZXHN G7615 v1 | ZX279132 · 10G PON · 1×2.5G + 3×1G · MT7916 Wi-Fi 6 · BBR / fq · LZMA / FIT · PassWall（Xray）· daed / honk · EasyTier · AdGuard Home | [fxfall/ZWRT][zwrt] |

## 默认

- 管理：`192.168.123.1` · `root` / 空密码
- 无线：`ImmortalWrt` / `12345678` · US · 5G 160MHz（设备支持时）
- 界面：MaoFan（备选 bootstrap）· 简体中文
- 时区：Asia/Shanghai · 漫游：usteer · 802.11k/v/r（开源无线机型）

## 使用

- **手动构建**：Actions 选机型或 `all`；`validate_only=true` 只校验，不编译不发布
- **自动构建**：每日 01:58 检查源码 / 插件 / 配置，有变化才构建；02:30 兜底清理
- **发布**：除 `validate_only=true` 外，所有构建都会发布成功机型的 Release，每机型保留 1 个
- **缓存**：ccache + host / toolchain 按兼容组共享，hostpkg 按机型独立

## 配置

| 文件 | 用途 |
| :--- | :--- |
| `Config/profiles.toml` | 机型、源码、特性、包策略 |
| `Config/devices/<机型>.config` | target / device 与差异配置 |
| `Config/packages.toml` | 第三方插件候选源 |
| `Config/firmware-defaults.toml` | 网络、主题、时区 |
| `Config/build-settings.toml` | 并发、定时、保留周期 |

可选私有覆盖：`Config/PRIVATE.config`、`Scripts/PRIVATE.sh`，不入库。

## 本地检查

需要 Python 3.11+。

```bash
python3 Scripts/build.py check
python3 Scripts/build.py plan --profile x86-64 --force
```

编译需在 Linux 上进行，详见 `python3 Scripts/build.py --help`。

## 注意

- 构建以上游板级默认配置为基线，只叠加机型差异；未授权的包移除或替换会直接失败。
- MT76 / MTK 两版不保证互刷，S20P 同理；H01 与 H10 不可混刷。
- G7615 仅适用于 v1；上游当前以 TTL/TFTP 内存引导验证为主，持久化前请核对 CU / CT 分区方案。
- 赵云使用 LZMA / FIT 内核，保留上游 7 MiB 内核区与 eMMC 布局，刷前确认引导器兼容。
- `recovery.itb` 是恢复镜像，不是原厂首次刷入包；首次登录请修改默认密码。

[viking]: https://github.com/VIKINGYFY/immortalwrt/tree/owrt
[padavan]: https://github.com/padavanonly/immortalwrt-mt798x-6.6/tree/mt798x-mt799x-6.6-mtwifi
[chasey]: https://github.com/chasey-dev/immortalwrt-mt798x-rebase/tree/25.12
[rtl]: https://github.com/crysister/rtl9617c-immortalwrt/tree/master
[zwrt]: https://github.com/fxfall/ZWRT/tree/next
