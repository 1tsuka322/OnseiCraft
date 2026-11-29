# OnseiCraft 构建与发版手册

> 本文件是**操作手册**，`MEMORY.md` 只留索引。每次发版照着跑即可。

## 一、版本号（三处，必须一起改）

| 位置 | 变量 |
|---|---|
| `work/app/main.py` | `VERSION = "x.y.z"` |
| `work/app/studio/__init__.py` | `__version__ = "x.y.z"` |
| `work/app/installer.iss` | `#define MyAppVersion "x.y.z"` |

⚠️ `work/pipeline/VERSION`（形如 `v0.1.0-beta.21`）是**管线自己的**版本号，**不是** app 版本。
用户看到的、`update.py` 比较的，是上面三处。

## 二、构建便携版与安装包

在已装好项目依赖、PyInstaller 和 Inno Setup 6 的 Windows 环境下，从仓库根运行 PowerShell 命令。

```powershell
.\work\app\build.ps1
.\work\app\build.ps1 -PortableOnly
```

第一条同时生成便携版和安装包，第二条仅生成便携版。`-Python` 可指定构建环境中的 `python.exe`。
脚本从 `PATH` 和 `%LOCALAPPDATA%\Programs\Inno Setup 6` 查找 `ISCC.exe`，也可用 `-Iscc` 指定路径。

每次构建使用 `work/tmp/builds/<构建编号>/`。脚本打印构建路径。

| 路径 | 内容 |
|---|---|
| `dist/OnseiCraft/` | 便携版（程序、运行时、`work/scripts`、`work/pipeline`、`work/presets`） |
| `installer/OnseiCraft-<版本>-Setup.exe` | 从同一次便携版输出打成的安装包 |
| `pybuild/` | PyInstaller 构建中间文件 |

便携版和安装包都排除了 `pipeline.local.json`。验证默认模型时用全新的用户配置。

标题栏使用 `studio/assets/onseicraft-wave.svg`。修改母版后，从仓库根运行
`python work/app/generate_icon.py`，重新生成窗口、便携版和安装包共用的多尺寸 ICO。

## 三、发布安装包

在自行管理的发布源创建版本，上传并验证安装包后再公开。用户可在设置中填写发布接口，
例如 `https://api.example.com/releases/latest`。安装包资源名以 `.exe` 结尾。

## 四、验证（四条都要过，别只看构建成功）

| 项 | 怎么验 |
|---|---|
| 下载链接 | `curl -sIL <browser_download_url>` → 200，`Content-Length` 与本地字节数一致 |
| 应用内检查更新 | 模拟旧版：`update.__version__='0.1.3'` 后调 `update.check(endpoint)`，应返回新 tag + 资产名/大小/URL |
| 静默安装 | `Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOICONS /DIR="<临时目录>"` → 退出码 0 |
| 装出来的东西 | 目录里有 `OnseiCraft.exe` + `work/scripts`(80+) + `work/presets`(17)；**默认模型解析到 v3**；exe 能启动 |

⚠️ `update.check(endpoint)` 返回 `None` 是**正确**的（当前已是最新），不是失败。
⚠️ 冒烟测试后**必须确认进程真的退出**，否则覆盖 exe 报 `Device or resource busy`。

### ⚠️⚠️ 静默安装测试会污染用户的正式安装（2026-11-13 真实事故）

Inno Setup 的静默安装**会写注册表卸载项、重建开始菜单快捷方式**——即使你装到临时目录。
测试完如果直接 `rm -rf <临时目录>`，就会留下：

- 注册表 `InstallLocation` 指向**已删除的目录**
- 开始菜单快捷方式指向**已删除的 exe** → **用户点图标打不开**

实测事故：装到 `work/tmp/install_test` 测试 → 删目录 → 用户开始菜单的 OnseiCraft 失效。

**正确做法（二选一）**：

```bash
# A. 测完用安装包自己的卸载程序卸掉（推荐）
"<临时目录>\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES

# B. 测完手工清注册表 + 快捷方式
#    删 HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{9E4C1A62-...}
#    删 %APPDATA%\Microsoft\Windows\Start Menu\Programs\OnseiCraft\
```

**绝不要**只删目录就完事。
另外测试时务必带 `/NOICONS`（不建桌面图标），减少污染面。

## 五、本机安装与备份

需要更新本机 `onseicraft/` 时，使用同一构建目录里的安装包覆盖安装，安装向导选原安装路径。
便携运行使用该次构建的 `dist/OnseiCraft/`。本机安装和用户数据的备份归档到 `work/backups/`。

## 六、清理

发版验证完成后，可清理该次构建的 `pybuild/` 和不再使用的便携版。需要重传的安装包可保留在同一构建目录的 `installer/`。
