# WinJUPOS MCP

面向 **Windows + WinJUPOS 12.4.1** 的本地 MCP Server。它为 Codex、ChatGPT Desktop 及其他兼容 MCP 的客户端提供受控的木星图像测量、图像去自转和木卫拖影修复流程。

> 项目处于 Alpha 阶段。GUI 自动化依赖 WinJUPOS 12.4.1 的窗口结构；执行 F11/F12 前后都应人工检查。

[English](README.md) | 简体中文（当前） | [参与开发与提交修改](CONTRIBUTING.md)

## 功能

- 查询 WinJUPOS 安装、版本、进程、当前天体和已打开模块。
- 使用 WinJUPOS 原生命令行计算中央经线和高度角。
- 打开图像测量、图像去自转、星历等模块。
- 为木星测量写入 UTC 时间，执行 F11 初始轮廓拟合并校正南北方向。
- 保存新的 `.ims` 测量文件和 `.icm` 去自转配方。
- 加载多张 `.ims`、设置逐帧 LD，并受控执行 F12 输出 48 位 PNG。
- 修复长时间跨度合成中被拉长的木卫和卫星影，同时保留真实单帧细节与 16 位 RGB 输出。
- 截取指定 WinJUPOS 窗口供视觉复核。
- 只读列举与检查 WinJUPOS 设置文件。

服务当前注册 22 个 MCP 工具。调用 `list_modules` 可查看稳定模块键。

## 环境要求

- Windows 10/11
- Python 3.11
- WinJUPOS 12.4.1（默认路径：`D:\WinJUPOS 12.4.1\WinJUPOS.x64.exe`）

## 安装

```powershell
git clone https://github.com/nuan-xing/winjupos-mcp.git
cd winjupos-mcp
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e .
```

手动启动：

```powershell
.\run_server.cmd
```

STDIO 服务启动后不会显示普通命令提示符，这是正常现象。

## MCP 配置示例

以下为 Codex `config.toml` 示例。请把仓库路径和允许访问的天文图片目录改成自己的实际路径：

```toml
[mcp_servers.winjupos]
command = 'C:\path\to\winjupos-mcp\run_server.cmd'

[mcp_servers.winjupos.env]
WINJUPOS_EXE = 'D:\WinJUPOS 12.4.1\WinJUPOS.x64.exe'
WINJUPOS_ALLOWED_ROOTS = 'D:\Astro;D:\WinJUPOS 12.4.1;C:\path\to\winjupos-mcp'
WINJUPOS_ARTIFACTS_DIR = 'C:\path\to\winjupos-mcp\artifacts'
```

多个允许目录使用英文分号分隔。修改 MCP 配置后需要重启客户端。

### 环境变量

| 变量 | 用途 |
| --- | --- |
| `WINJUPOS_EXE` | WinJUPOS x64 可执行文件路径 |
| `WINJUPOS_ALLOWED_ROOTS` | MCP 可读写的本地根目录，英文分号分隔 |
| `WINJUPOS_ARTIFACTS_DIR` | 窗口截图输出目录 |
| `WINJUPOS_MAX_ARTIFACTS` | 自动保留的最近截图数量，默认 50 |

## 推荐去自转流程

1. `set_planet("jupiter")`。
2. `open_image_for_measurement(...)` 打开单帧图片。
3. 调用 `configure_image_measurement(...)`、`auto_align_jupiter()`、`ensure_jupiter_north_up()`。
4. 用 `capture_window("image_measurement")` 人工复核轮廓、时间、中央经线和方向。
5. `save_image_measurement(...)` 保存新的 `.ims`，逐帧重复。
6. 打开 `derotation_images`，调用 `add_derotation_measurements(...)`、`set_derotation_ld_values(...)` 和 `configure_derotation_output(...)`。
7. 用 `capture_window("derotation_images")` 检查顺序、平均参考时刻、LD、方向和输出设置。
8. `save_derotation_settings(...)` 保存 `.icm`，再调用 `execute_image_derotation(...)`。
9. 如果木卫或卫星影出现拖影，调用 `repair_derotation_satellites(...)` 输出一个新的修复 PNG。

## 木卫与卫星影修复

WinJUPOS 的行星表面去自转不会跟踪快速移动的卫星。`repair_derotation_satellites` 会先抑制完整运动轨迹，再从距离参考时刻最近的真实单帧中提取高频信息，移动到插值位置。它不使用生成式修图，也不会把四张变形影像再次平均成木卫。

`feature_tracks` 中的每一项代表一枚卫星或一个投影：

```json
{
  "name": "moon_shadow",
  "centers": [[232, 312], [241, 312], [251, 311], [254, 311]],
  "radius_x": 10.5,
  "radius_y": 8.5
}
```

- `centers` 必须与按时间排序的 `source_paths` 一一对应。
- 所有时间必须包含 `Z` 或明确的 UTC 偏移量。
- 工具默认在相邻帧之间线性计算参考时刻的位置。
- 若输出发生额外平移，可用 `target_center: [x, y]` 覆盖插值坐标。
- 输入原片和去自转图必须尺寸一致。
- 输出必须是不存在的新 PNG；输入永远不会被覆盖。

## 安全边界

- 所有路径都必须位于 `WINJUPOS_ALLOWED_ROOTS` 下。
- GUI 操作使用进程内互斥，避免同时改变 WinJUPOS 的有状态窗口。
- 不提供通用鼠标、键盘、命令执行或 WinJUPOS 宏工具。
- 不伪造或修改 `.ims/.icm/.ics/.drs/.wjm` 二进制内容，只让 WinJUPOS 自己读写。
- F11 只是初始拟合，不能替代人工轮廓和经纬网检查。
- F12 只通过高层工具开放，并拒绝覆盖已有输出。
- `artifacts/`、`jobs/`、虚拟环境、缓存和用户图片默认不进入 Git。

## 测试

不连接 WinJUPOS GUI 的单元测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

本机安装 WinJUPOS 后可运行 STDIO 冒烟测试：

```powershell
.\.venv\Scripts\python.exe .\tests\smoke_stdio.py
```

`smoke_gui_stdio.py` 会实际打开窗口，仅建议在没有未保存 WinJUPOS 工作时运行。

## 参与开发

这是公开仓库，任何人都可以 Fork 后提交 Pull Request。需要长期共同维护时，仓库所有者也可以在 GitHub 的 **Settings → Collaborators** 中邀请指定账号获得直接写入权限。分支、测试、隐私与安全要求见 [中文贡献指南](CONTRIBUTING.md)。

## 当前限制

- 仅验证 WinJUPOS 12.4.1 x64。
- GUI 文本和窗口类可能随 WinJUPOS 版本变化。
- 卫星修复目前需要提供每张原片中的目标中心坐标；它会自动完成时间插值和合成，但不会自动识别所有卫星。
- 当前受控去自转输出使用 PNG；WinJUPOS 的专有二进制设置格式不由本项目解析或重写。
