<p align="center">
  <img src="docs/icon.svg" width="92" height="92" alt="Local DEB Installer">
</p>

<h1 align="center">Local DEB Installer</h1>

<p align="center"><strong>双击 DEB，把安装交给 pacman。</strong></p>
<p align="center">核对软件信息 · 转换并检查 · 系统认证安装</p>

<p align="center">
  <a href="https://github.com/konijiwa286/local-deb-installer/releases/tag/v1.0.6"><img src="https://img.shields.io/badge/version-1.0.6-2563eb?style=flat-square" alt="版本 1.0.6"></a>
  <a href="#quick-start"><img src="https://img.shields.io/badge/Python-3.14%2B-3776ab?style=flat-square" alt="Python 3.14+"></a>
  <img src="https://img.shields.io/badge/Arch%20%2F%20CachyOS-x86__64-16a085?style=flat-square" alt="Arch / CachyOS x86_64">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-5b5bd6?style=flat-square" alt="MIT License"></a>
</p>

<p align="center">
  <a href="https://github.com/konijiwa286/local-deb-installer/releases/download/v1.0.6/local-deb-installer-1.0.6-1-any.pkg.tar.zst"><strong>⬇ 下载 1.0.6 安装包</strong></a> ·
  <a href="https://github.com/konijiwa286/local-deb-installer/releases">全部版本</a>
</p>
<p align="center">
  <a href="#quick-start">快速开始</a> ·
  <a href="#usage">使用流程</a> ·
  <a href="#faq">常见问题</a> ·
  <a href="CHANGELOG.md">更新记录</a> ·
  <a href="https://github.com/konijiwa286/local-deb-installer/issues">反馈问题</a>
</p>

---

## 👋 介绍

Local DEB Installer 是适用于 **Arch Linux / CachyOS、KDE、x86_64** 的本地 DEB 安装器。双击 `.deb` 文件，核对软件信息，再由系统认证窗口授权安装。完成安装的软件由 pacman 管理，可正常查询和卸载。

后端使用 Python 标准库，界面由 KDialog 和 Zenity 提供。转换阶段以普通用户运行，仅 pacman 安装事务请求管理员权限。

| 核对信息 | 转换与检查 | 安装与管理 |
| :--- | :--- | :--- |
| 包名、版本、架构、描述和脚本提示 | 私有输入快照、归档与脚本检查、debtap 转换 | Polkit 认证、pacman 事务、结果通知和日志 |

## ✨ 功能

- 显示包名、版本、架构、描述及维护脚本提示，确认后安装。
- 确认前建立私有输入快照，安装期间使用同一份文件。
- 检查归档路径、链接、特殊权限、包元数据及安装脚本语法。
- 检查依赖与安装事务，区分成功、失败和管理员认证取消。
- 提供进度窗口、安装日志和任务清理。
- Google Chrome 稳定版提供专用 Arch 适配，保留官方载荷中的沙箱权限，移除 Debian 更新任务。

<a name="quick-start"></a>

## ⬇️ 快速开始

### 1. 准备环境

需要 **x86_64 系统、Python 3.14 或更高版本、KDialog、Zenity、Polkit、xdg-utils、libarchive、zstd**，以及 **debtap 3.6.3**。

先安装运行依赖和 debtap。debtap 通常需要从 AUR 获取；首次使用前由管理员初始化转换数据库：

```bash
sudo debtap -u
```

### 2. 下载安装包

**[点击下载 local-deb-installer-1.0.6-1-any.pkg.tar.zst](https://github.com/konijiwa286/local-deb-installer/releases/download/v1.0.6/local-deb-installer-1.0.6-1-any.pkg.tar.zst)**

在下载目录运行：

```bash
sudo pacman -U --needed ./local-deb-installer-1.0.6-1-any.pkg.tar.zst
```

pacman 会处理已配置仓库中可用的依赖。安装包的 `any` 表示安装器使用 Python 源码分发；当前 DEB 转换功能支持 x86_64 系统中的 amd64 / all 包。

<details>
<summary><strong>希望从源码构建？</strong></summary>

```bash
git clone https://github.com/konijiwa286/local-deb-installer.git
cd local-deb-installer
makepkg --noconfirm
sudo pacman -U --needed ./local-deb-installer-1.0.6-1-any.pkg.tar.zst
```

</details>

### 3. 启用双击安装

```bash
xdg-mime default local-deb-installer.desktop application/vnd.debian.binary-package
xdg-mime default local-deb-installer.desktop application/x-deb
```

也可以在应用菜单中打开“DEB 安装器”，选择文件。

<a name="usage"></a>

## ✨ 使用流程

1. **选择文件**：双击 DEB，或运行 `local-deb-installer /path/to/package.deb`。
2. **核对信息**：检查包名、版本、架构、描述和维护脚本提示，点击“安装”。
3. **转换校验**：普通用户完成转换，检查归档、依赖和脚本语法。
4. **认证安装**：通过系统管理员认证执行 pacman，查看成功、失败或取消结果。

安装器在确认前建立私有快照，后续使用同一份输入；确认期间原文件被替换不会改变本次安装内容。

<a name="faq"></a>

## ❓ 常见问题

<details>
<summary><strong>所有 DEB 都能安装吗？</strong></summary>

格式转换成功不等于 Debian 应用可以在 Arch 正常运行。包名映射、Debian 专用维护脚本和缺少对应库的软件仍可能需要人工适配。优先使用发行版或 AUR 中已有的适配包。

通用转换使用 [debtap](https://github.com/helixarch/debtap)。本版本兼容补丁限定 **debtap 3.6.3**；补丁目标或版本不匹配时会停止。安装器不通过删除安装脚本、忽略必需依赖或关闭签名校验强制安装。

</details>

<details>
<summary><strong>Chrome 为什么使用专用适配？</strong></summary>

Google Chrome 稳定版使用 Arch 包名和依赖，保留原始载荷中的沙箱权限，移除 Debian 更新任务，不执行 Debian 维护脚本。

匹配条件为 `google-chrome-stable`、amd64 及四段数字加 Debian 修订号的版本。包名匹配不构成来源认证，请确认 DEB 来自 Google 官方。

</details>

<details>
<summary><strong>安装失败后在哪里看日志？</strong></summary>

结果窗口会给出日志位置。默认目录：

- 日志：`${XDG_STATE_HOME:-~/.local/state}/local-deb-installer/logs/`。
- 任务缓存：`${XDG_CACHE_HOME:-~/.cache}/local-deb-installer/`。
- 任务结束后清理大体积文件，保留最近五个已结束任务的诊断报告；独立日志保留。
- 日志写入失败时，结果窗口说明情况，诊断输出转到标准错误，安装结果按实际事务结果显示。

</details>

<details>
<summary><strong>如何卸载安装器？</strong></summary>

先将两个 DEB MIME 类型的默认应用恢复为此前的程序，再运行：

```bash
sudo pacman -R local-deb-installer
```

通过安装器安装的软件仍由 pacman 独立管理。

</details>

## 🤝 开发与测试

测试需要 Linux x86_64、Python 3.14+、已安装的 debtap 3.6.3 及其数据库和转换工具。GUI 边界和管理员安装边界由测试替身隔离，测试不安装软件。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
bash -n PKGBUILD
desktop-file-validate packaging/local-deb-installer.desktop
```

当前回归测试共 55 项，覆盖归档检查、快照生命周期、转换兼容补丁、维护脚本、日志故障、Chrome 适配和安装事务。

## 📁 项目结构

- `deb_installer/core.py`：DEB 检查、debtap 兼容、Arch 包检查及安装。
- `deb_installer/gui.py`：中文桌面界面、进度与日志。
- `deb_installer/chrome.py`：Chrome 专用适配。
- `tests/`：回归测试。
- `packaging/`：启动脚本和 Desktop Entry。
- `PKGBUILD`：Arch 软件包构建配置。

## ❤️ 致谢

- [debtap](https://github.com/helixarch/debtap)：DEB 转 Arch 包的通用转换器。
- KDialog、Zenity、Polkit、pacman：桌面交互、管理员认证及包管理。

## 📄 许可证

本项目代码采用 [MIT License](LICENSE)。debtap 是独立安装和运行的上游项目，其代码及许可证归原项目所有。本仓库不包含 debtap 的完整脚本或第三方应用的二进制载荷。
