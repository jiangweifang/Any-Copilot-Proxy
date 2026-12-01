# Any-Copilot-Proxy

本地多渠道 AI 模型网关（纯 Python 实现），将 **GitHub Copilot**、**Microsoft 365 Copilot** 和 **Google Antigravity** 统一暴露为 **OpenAI Chat Completions 兼容接口**。

- **三渠道并存**：共用同一本地端口（默认 `http://127.0.0.1:4140/v1`），按模型 ID 自动路由：
  - GitHub Copilot：保留原模型 ID
  - Microsoft 365 Copilot：`m365/` 前缀
  - Google Antigravity：`agy/` 前缀
- **跨平台**：支持 Windows / macOS / Linux 桌面端（PySide6/Qt，中英文界面）及无界面 CLI / Docker，无需 Node.js 或 .NET。

> 非 GitHub、Microsoft 或 Google 官方项目。请使用自有有效订阅并遵守各服务商及组织的使用政策。

---

## 快速开始

### 方式一：让 AI Agent 帮你装

直接复制下面这句话发给你的 AI 助手：

```text
请按 README 帮我安装并启动 https://github.com/jiangweifang/Any-Copilot-Proxy，先确认是桌面还是无界面服务器，需要浏览器授权时提醒我，完成后验证服务并告诉我访问地址。
```

### 方式二：手动安装

前置要求：**Python 3.11+**（支持 Conda）和 **Git**。安装脚本会创建独立的 `.venv`，不影响系统或 Conda 环境。

```bash
git clone https://github.com/jiangweifang/Any-Copilot-Proxy.git
cd Any-Copilot-Proxy
```

| 场景 | 安装方式 | 后续启动 |
| --- | --- | --- |
| Windows 桌面 | 双击 `install-startup.bat` | `.\start.ps1` |
| macOS / Linux 桌面 | `sh install.sh` | `sh start.sh` |
| Linux 服务器（无界面） | `sh install.sh --headless` | `sh start.sh --headless` |
| 已激活 Conda / 指定 Python | `python bootstrap.py`（无界面加 `--headless`） | 同上 |

- Windows 找不到 Python 时可手动指定：`.\install-startup.ps1 -Python "C:\path\to\python.exe"`
- 内网镜像可在安装前设置环境变量 `PIP_INDEX_URL`（勿含账号密码）
- 从旧版 Node 升级前，请先退出旧托盘与服务

### 接入客户端（VS Code / WorkBuddy / 任意 OpenAI 客户端）

| 配置项 | 默认值 |
| --- | --- |
| 协议 | OpenAI Chat Completions |
| Base URL | `http://127.0.0.1:4140/v1` |
| API Key | 留空（客户端必填时填 `unused`） |
| 模型列表 | 自动从 `http://127.0.0.1:4140/v1/models` 获取 |

现成配置示例：[VS Code 示例](examples/vscode-chatLanguageModels.json) · [WorkBuddy 示例](examples/workbuddy-models.json)

---

## 渠道配置

### 1. GitHub Copilot
安装后打开桌面端（或运行 CLI `login`），按提示在浏览器完成 GitHub 设备授权即可使用。

### 2. Google Antigravity (`agy/`)
通过官方 `agy` CLI + Google 个人账号 OAuth 接入，支持动态发现模型与思考档位（`reasoning_effort`）。
- **桌面端**：在「模型渠道 → Google Antigravity」点击 **安装 agy CLI** 并完成登录。
- **CLI**：支持 `agy-install`、`agy-login`、`agy-logout`、`agy-status`。
- **一键同步 VS Code 模型配置**（自动写入各模型支持的思考档位，无需手写）：

```powershell
.\.venv\Scripts\python.exe -m copilot_proxy.cli agy-vscode-config --root . --output "$env:APPDATA\Code\User\chatLanguageModels.json"
```

### 3. Microsoft 365 Copilot (`m365/`)
通过配套 Edge 扩展 + Native Messaging 同步网页授权（支持后台自动续期，暂不支持无界面 / Docker）。

1. 在项目虚拟环境中安装扩展宿主入口：
   ```bash
   python -m pip install --no-deps -e .
   ```
2. 在 Edge 打开 `edge://extensions`，加载本仓库的 `browser-extension` 目录并复制扩展 ID。
3. 注册本机宿主并在扩展弹窗点击 **连接此安装**，随后在 Edge 登录 M365 网页：
   ```bash
   python -m copilot_proxy.m365_copilot.setup register --root <项目目录> --extension-id <扩展ID>
   ```
   > 其他常用命令：`status`（查状态）、`verify`（验目录）、`disconnect`（退出本地授权）、`unregister`（解除注册）。会话适配参考自 [M365CopilotVSCode](https://github.com/cristiancastineiras/M365CopilotVSCode)，代码独立实现。

---

## 桌面功能与配置

桌面端包含三个标签页：
- **模型渠道**：管理 GitHub、M365、Antigravity 三个渠道的登录、开关与独立设置。
- **网络设置**：只读检测 TUN 虚拟网卡、配置上游 HTTP / SOCKS5 代理（支持测试连通，保存立即生效）、修改监听地址与端口。
- **应用设置**：切换中英文界面、管理开机自启动、开关与查看运行日志、一键卸载。

### 配置文件 `adapter-config.json`

监听与代理配置统一保存在项目根目录的 `adapter-config.json`（登录凭据独立保存在系统用户目录，不写入此文件）：

```json
{
  "host": "127.0.0.1",
  "port": 4140,
  "bridgePort": 4141,
  "proxy": {
    "type": "none",
    "host": "",
    "port": 8080,
    "username": "",
    "password": ""
  }
}
```

- `host`：`127.0.0.1` 仅本机访问，`0.0.0.0` 允许局域网访问。**切勿将端口暴露到公网**，也勿将含密码的配置文件提交到 Git。
- `proxy.type`：支持 `none` / `http` / `socks5`。直连模式不读取系统代理（已开启 TUN 接管路由时可保持 `none`）。
- 端口说明：`port` 为主接口（`/v1/models`、`/v1/chat/completions`），`bridgePort` 为兼容端口（额外提供 `/v1/responses`）。
- Antigravity 可选配置：可在 `antigravity` 字段中设置 `contextWindow`、`maxOutputTokens` 或 `excludedModels`（隐藏指定 `agy/` 模型）。

---

## CLI 与 Docker

### CLI 命令（无需桌面环境）

```bash
python -m copilot_proxy.cli login    --root <项目目录>   # GitHub 登录（完成后退出）
python -m copilot_proxy.cli serve    --root <项目目录>   # 启动网关服务
python -m copilot_proxy.cli status   --root <项目目录>   # 查看状态与日志路径
python -m copilot_proxy.cli models   --root <项目目录>   # 查看可用模型
python -m copilot_proxy.cli start|stop|logout|shutdown --root <项目目录>
```

### Docker（无界面，支持 GitHub 渠道）

运行前请先将 `adapter-config.json` 中的 `host` 改为 `0.0.0.0`（若需访问宿主机代理，`proxy.host` 填 `host.docker.internal`）：

```bash
docker compose build
docker compose run --rm proxy login --root /config   # 先完成登录
docker compose up -d                                 # 启动后台服务
docker compose logs -f proxy
```

修改配置后执行 `docker compose up -d --force-recreate` 生效；`docker compose down -v` 会一并清理登录卷。

---

## 卸载、日志与排错

- **卸载**：桌面端点击 **应用设置 → 卸载**，或运行 `uninstall.bat` / `sh uninstall.sh` 清理自启动、登录数据与配置；**退出程序后手动删除项目目录**即可。
- **日志**：默认开启，可在桌面「应用设置 → 打开日志」查看，或通过 `copilot-proxy status` 获取 `logFile` 路径（不记录对话正文与密钥）。
- **中断排查**：同目录的 `diagnostics.log` 单独保存错误摘要，通过 `request=` 对应响应头 `X-Request-ID`；记录模型、错误类别和工具 JSON 出错位置，不保存正文、思考内容或工具参数。CLI 状态中的 `diagnosticLogFile` 返回其路径。
- 两类日志均跨重启保留，各自按 **2 MiB × 4 个文件**轮转（并非永久保留全部历史）；关闭日志开关会停止两者写入。升级后需重启程序一次，下次出错时提供大致时间即可回查保留的记录。

| 常见问题 | 排查建议 |
| --- | --- |
| 找不到 Python | 激活 Python 3.11+ Conda 环境，或用 `-Python` 指定解释器路径 |
| 端口冲突 | 确认已退出旧版 Node 进程，或修改 `adapter-config.json` 中的端口 |
| 无法获取模型 / 超时 | 在「网络设置」检查代理并点击测试连接；直连需确认已开 TUN 或网络直通 |
| 返回 `401` / `403` | 检查对应渠道登录状态、订阅权限或组织策略 |

<details>
<summary>开发与测试</summary>

```bash
python -m pip install -c constraints.txt -e ".[desktop]"   # 仅核心用 -e .
python -m unittest discover -s tests -v
```

- 源码结构：`github_copilot/`、`m365_copilot/`、`antigravity/` 分别对应三渠道；`chat_bridge.py`、`network.py`、`runtime.py`、`config.py`、`desktop.py` 为公共核心与桌面界面。
- M365 可选合成上下文探测工具：`python -m pip install -c constraints.txt -e ".[benchmark]"` 后运行 `python -m copilot_proxy.m365_copilot.benchmark --root <项目目录> --model <模型ID>`（默认仅预览计划，加 `--run` 才会发送真实请求）。

</details>
