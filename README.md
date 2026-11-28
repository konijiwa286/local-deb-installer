# Local DEB Installer · DEB 本地安装器

在 Arch Linux / CachyOS 的 KDE 桌面中双击安装本地 `.deb` 文件。以普通用户完成检查和转换，仅在安装阶段通过 Polkit 调用 pacman；安装的软件由 pacman 管理。

当前版本：**1.0.6**。支持 x86_64 系统中的 amd64 / all DEB。

## 功能

- 显示包名、版本、架构、描述及维护脚本提示，确认后安装。
- 确认前建立私有输入快照，安装期间使用同一份文件。
- 检查归档路径、链接、特殊权限、包元数据及安装脚本语法。
- 检查依赖与安装事务，区分成功、失败和管理员认证取消。
- 提供进度窗口、安装日志和任务清理。
- Google Chrome 稳定版提供专用 Arch 适配，保留官方载荷中的沙箱权限，移除 Debian 更新任务。

## 兼容范围

格式转换成功不等于 Debian 应用可以在 Arch 正常运行。包名映射、Debian 专用维护脚本和缺少对应库的软件仍可能需要人工适配。优先使用发行版或 AUR 中已有的适配包。

通用转换使用 [debtap](https://github.com/helixarch/debtap)。本版本兼容补丁限定 **debtap 3.6.3**；补丁目标或版本不匹配时会停止。安装器不通过删除安装脚本、忽略必需依赖或关闭签名校验强制安装。

Chrome 专用适配匹配 `google-chrome-stable`、amd64 及四段数字加 Debian 修订号的版本。包名匹配不证明文件来源，需自行确认 DEB 来自 Google 官方。

## 安装

需要 Python 3.14 或更高版本，以及 KDialog、Zenity、Polkit、xdg-utils、libarchive、zstd、debtap 3.6.3。Python 使用标准库，无第三方 Python 依赖。

先在 Arch 环境中安装运行依赖及 debtap，并由管理员初始化其数据库：

```bash
sudo debtap -u
```

从仓库根目录构建安装器：

```bash
makepkg --noconfirm
pkexec /usr/bin/pacman -U ./local-deb-installer-1.0.6-1-any.pkg.tar.zst
```

将 DEB 关联到安装器：

```bash
xdg-mime default local-deb-installer.desktop application/vnd.debian.binary-package
xdg-mime default local-deb-installer.desktop application/x-deb
```

## 使用

双击 DEB 文件，或从应用菜单打开“DEB 安装器”。也可以运行：

```bash
local-deb-installer /path/to/package.deb
```

以普通用户启动，核对确认窗口后安装，并在系统提示时完成管理员认证。

## 日志和缓存

- 日志：`${XDG_STATE_HOME:-~/.local/state}/local-deb-installer/logs/`。
- 任务缓存：`${XDG_CACHE_HOME:-~/.cache}/local-deb-installer/`。
- 任务结束后清理大体积文件，保留最近五个已结束任务的诊断报告；独立日志保留。
- 日志写入失败时，结果窗口说明情况，诊断输出转到标准错误，安装结果按实际事务结果显示。

## 开发与测试

测试需要 Linux x86_64、Python 3.14+、已安装的 debtap 3.6.3 及其数据库和转换工具。GUI 边界和管理员安装边界由测试替身隔离，测试不安装软件。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
bash -n PKGBUILD
desktop-file-validate packaging/local-deb-installer.desktop
```

当前回归测试共 55 项，覆盖归档检查、快照生命周期、转换兼容补丁、维护脚本、日志故障、Chrome 适配和安装事务。

## 卸载

先将两个 DEB MIME 类型的默认应用恢复为此前的程序，再卸载：

```bash
sudo pacman -R local-deb-installer
```

通过安装器安装的软件仍由 pacman 独立管理。

## 项目结构

- `deb_installer/core.py`：DEB 检查、debtap 兼容、Arch 包检查及安装。
- `deb_installer/gui.py`：中文桌面界面、进度与日志。
- `deb_installer/chrome.py`：Chrome 专用适配。
- `tests/`：回归测试。
- `packaging/`：启动脚本和 Desktop Entry。
- `PKGBUILD`：Arch 软件包构建配置。

## 许可与致谢

本项目代码采用 [MIT License](LICENSE)。debtap 是独立安装和运行的上游项目，其代码及许可证归原项目所有。本仓库不包含 debtap 的完整脚本或第三方应用的二进制载荷。
