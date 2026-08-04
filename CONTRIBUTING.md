# 参与 WinJUPOS MCP 开发

感谢参与这个项目。项目涉及 Windows GUI 自动化和天文图像处理，修改时既要验证功能，也要保护用户的原片、观测信息和本机路径。

## 两种协作方式

### Fork 与 Pull Request

公开仓库允许任何 GitHub 用户参与：

1. 在 GitHub 点击 **Fork**，把仓库复制到自己的账号。
2. 从 Fork 创建功能分支，例如 `feature/add-saturn-workflow`。
3. 修改并运行测试。
4. 推送到自己的 Fork。
5. 向 `nuan-xing/winjupos-mcp` 的 `main` 分支提交 Pull Request。

这种方式不需要仓库写入权限，也是外部贡献者的推荐方式。

### Collaborator 直接协作

仓库所有者可以进入 **Settings → Collaborators**，邀请指定 GitHub 账号。接受邀请后，对方可以向本仓库推送分支，不必先 Fork；仍建议通过 Pull Request 合并到 `main`，以便运行 CI 和检查改动。

不要把账号密码、访问令牌或 GitHub CLI 登录信息交给其他人。

## 本地开发

```powershell
git clone https://github.com/nuan-xing/winjupos-mcp.git
cd winjupos-mcp
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e .
```

运行不依赖 WinJUPOS GUI 的测试：

```powershell
.\.venv\Scripts\python.exe -m compileall -q winjupos_mcp tests
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

安装 WinJUPOS 12.4.1 后，还可以运行：

```powershell
.\.venv\Scripts\python.exe .\tests\smoke_stdio.py
```

`smoke_gui_stdio.py` 会真正操作 WinJUPOS 窗口。运行前请关闭或保存其他 WinJUPOS 工作，避免影响未保存内容。

## 分支与提交建议

- 一个分支只处理一个相对独立的问题。
- 分支名可使用 `feature/...`、`fix/...` 或 `docs/...`。
- 提交信息应简短说明结果，例如 `Add Saturn measurement support`。
- 不要直接向 `main` 强制推送，也不要改写已经公开的提交历史。
- Pull Request 应说明修改内容、原因、风险以及实际运行过的测试。

## Pull Request 检查清单

- [ ] 没有提交 `.venv/`、`jobs/`、`artifacts/`、缓存或构建目录。
- [ ] 没有提交天文原片、处理成品、包含观测者身份的 `.ims` 文件或截图。
- [ ] 没有提交访问令牌、账号信息、绝对个人路径或其他敏感数据。
- [ ] 新的写操作受 `WINJUPOS_ALLOWED_ROOTS` 限制，并拒绝意外覆盖文件。
- [ ] GUI 操作保持高层、受控，没有加入任意鼠标、键盘、宏或命令执行入口。
- [ ] 对 F11/F12 等高风险步骤保留人工视觉复核要求。
- [ ] 新功能包含适当测试，现有测试全部通过。
- [ ] 用户可见行为或参数变化已经更新 README。

## 报告问题

提交 Issue 时请提供：

- Windows、Python 与 WinJUPOS 版本；
- 调用的 MCP 工具和参数结构；
- 可复现步骤与完整错误文本；
- 是否能在 WinJUPOS 手动操作中复现。

请先删除日志或截图中的用户名、本机目录、观测者姓名和其他隐私信息。不要上传原始观测数据，除非你明确拥有公开它的权利。

## 项目边界

- 当前主要验证 WinJUPOS 12.4.1 x64。
- 不伪造或修改 WinJUPOS 专有二进制设置文件。
- 不接受绕过路径限制、覆盖保护或人工复核的通用自动化入口。
- 卫星修复必须使用真实源帧信息，不生成虚构的天文细节。
