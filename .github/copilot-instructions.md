# Repository Engineering Instructions (Any-Copilot-Proxy)

本文件记录项目的架构分层、硬性约束与行为边界。所有修改必须遵守以下规则；面向用户的简要说明保持在 `README.md`，不要将内部实现细节重新堆回 `README.md`。

## 1. 架构与源码分层

纯 Python 3.11+ 项目（使用项目内独立 `.venv`，依赖版本由 `constraints.txt` 固定），无 Node.js 或 .NET 运行时。

- `src/copilot_proxy/github_copilot/`：GitHub Copilot 设备授权、模型目录与上游客户端。
- `src/copilot_proxy/m365_copilot/`：M365 授权（`auth.py`）、BizChat WebSocket/SignalR 客户端（`client.py`）、协议适配（`protocol.py`）、Native Messaging 宿主（`native_host.py`）、安装注册（`setup.py`）与合成上下文探测（`benchmark.py`）。
- `src/copilot_proxy/antigravity/`：Antigravity（`agy/`）官方 `agy acp` 子进程协议桥接（`acp.py`）、`oauth-personal` 授权管理（`auth.py`）、安装器（`installer.py`）与聊天客户端（`client.py`）。
- 公共层：`chat_bridge.py`（受校验 `<tool_call>` 文本工具协议）、`network.py`（公共网络与代理，**不得包含具体渠道授权逻辑**）、`net_probe.py`（只读 TUN/路由检测）、`runtime.py`（路由、生命周期与私有控制通道）、`config.py`（配置管理）、`protocol.py`（OpenAI/Responses 协议转换）、`desktop.py`（PySide6/Qt 桌面端）、`i18n.py`（中英文切换）、`logging_setup.py`（日志与脱敏）、`cli.py`（无 Qt 依赖 CLI）、`platforms.py`（平台自启动与目录隔离）。
- `browser-extension/`：M365 自有 Edge 扩展。

## 2. 多渠道路由与 HTTP 接口约束

- **三渠道共用端口**：GitHub Copilot（无前缀）、M365（`m365/`）、Antigravity（`agy/`）共用同一 `host:port`，**不增加渠道切换按钮**，按 `model` 字段前缀路由。
- **双端口均由同一 Python 进程监听**（不再运行 Node 桥接进程）：`port` 提供 `/v1/models`、`/v1/chat/completions`；`bridgePort` 为兼容端口，额外提供 GitHub `/v1/responses`（M365 不支持 `/v1/responses`）。两端口须为 `1..65535` 内不同整数。
- **渠道隔离**：三个渠道独立维护登录、模型目录与请求。仅登录任一可用渠道即可启动服务；退出单个渠道只清除该渠道登录与目录，不影响其他渠道、代理或自启动；无任何可用渠道时才停止业务接口。**不自动跨渠道重发生成请求**。
- **目录缓存与路由**：各渠道按需缓存模型目录 5 分钟；未知模型最多每 10 秒提前刷新一次；修改代理清空目录与路由缓存。GitHub 优先按 `supported_endpoints` 路由，仅当上游明确不支持 Chat Completions 时回退 Responses；配置中的可选 `models` 仅可覆盖路由属性，不可凭空新增账号目录外的模型。
- **请求体与能力边界**：
  - HTTP 请求体统一上限 **16 MiB**；不校验本地 API Key 或浏览器 Origin。
  - GitHub Responses 路径仅支持 `n=1`，不支持 `stop`。
  - 未登录时不监听业务端口（Docker 健康检查在未登录时显示不健康属于预期）。

## 3. 安全、隐私与数据隔离

- **目录按安装路径隔离**：
  - Windows: `%LOCALAPPDATA%\GithubCopilotProxy\<目录哈希>`
  - macOS: `~/Library/Application Support/GithubCopilotProxy/<目录哈希>`
  - Linux: `${XDG_CONFIG_HOME:-~/.config}/GithubCopilotProxy/<目录哈希>`
- **文件职责分离**：
  - 根目录 `adapter-config.json`：仅保存监听（`host`/`port`/`bridgePort`）、上游代理（`proxy`）、日志开关（`logging.enabled`）、Antigravity 配置等；`examples/` 仅供参考，程序不得自动读取。
  - 私有用户目录：保存登录凭据、界面语言（`ui.json`）、运行日志（`logs/gateway.log`）。凭据不得写入 `adapter-config.json`；不得读取其他 Copilot 工具或 VS Code 扩展共享的登录缓存。
- **私有控制通道**：CLI / 桌面控制命令仅通过监听回环地址、带随机认证口令的私有通道通信，不得暴露到业务 HTTP 接口；`proxy-set` / `proxy-test` 从 stdin 读取 JSON，避免凭据出现在进程命令行。
- **日志与脱敏**：`logs/gateway.log` 单文件上限 2 MiB、保留 3 个轮转文件（`.1`~`.3`）。**绝不记录**聊天正文、工具参数、图片、令牌、密钥或代理密码，并对常见凭据与 URL 查询参数脱敏。响应头带 `X-Request-ID` 对应日志 `request=`；流式请求若中途失败，即使 HTTP 状态为 200 也必须记录为 `outcome=error`。
- **持久诊断**：`logs/diagnostics.log` 仅接收 `copilot_proxy.diagnostics` 的警告/错误，独立按 2 MiB + 3 个备份轮转、跨重启保留，跟随同一日志开关及卸载清理。只记录请求编号、渠道/模型、错误分类、JSON 字符位置/行列、分块与长度计数、解析状态；不得记录原始工具 JSON、思考正文或带参数内容的异常/堆栈。状态接口通过 `diagnosticLogFile` 暴露路径。
- **网络安全**：TLS 校验始终启用；程序绝不自动修改系统防火墙、系统代理、网卡或路由；不强杀未知进程。

## 4. 渠道专属约束

### M365 Copilot (`m365/`)
- **授权链路**：自有 Edge 扩展 → Native Messaging → 私有用户目录。不得安装原 `M365CopilotVSCode` 扩展、不使用 `51827` 或浏览器调试端口、不读取刷新令牌/证书/全量浏览器缓存/VS Code 凭据存储。当前不支持无界面 / Docker 授权。
- **内部管理端口**：默认 `0`（系统分配回环空闲端口，扩展端 `0` 自动发现），不可与业务端口冲突；端口不一致时必须明确报错，不得静默连接其他服务。
- **扩展状态与自动续期**：
  - 网关未运行不等于令牌未获取；本地宿主不可达时必须显示「状态未知」，不得冒充「未获取」。
  - 账号栏仅展示上游提供的真实用户名，不得从账号类型推测姓名。
  - 自动续期默认开启：每分钟检查，已知到期前 **12 分钟**开始尝试；先读页面已有新令牌，否则打开专用后台页（不抢焦点、不刷新用户已有聊天页），最多重试 3 次（间隔 2、4 分钟，末次等 2 分钟），尝试次数与退避跨后台重启持久化；用户接管后台页后不再刷新或关闭；**绝不自动发送聊天消息**，也不得为加密个人令牌编造到期时间。
  - 主窗口关闭「启用 M365 授权同步」只阻止新授权写入并暂停自动续期，保留已有登录。
- **协议与参数边界**：
  - 每次请求使用独立 BizChat 会话携带客户端历史，**不自动裁剪历史后重试**。
  - 本地保护上限：输入文本 + 工具定义 ≤ **2 Mi 字符**，输出适配 ≤ **256,000 字符**，同时受 16 MiB HTTP 限制；最多 4 张图片（单张 ≤ 10 MiB，支持 PNG/JPEG/GIF/WebP/BMP data URL；直连时支持公开 HTTPS URL，不跟随重定向、不访问私网）。
  - 工具调用通过受校验文本协议转 OpenAI `tool_calls`，网关**绝不执行**模型命令；支持 `tool_choice`（`auto`/`none`/`required`/指定函数）与 `parallel_tool_calls`，非法参数或未知工具明确报错。
  - M365 / Antigravity 共用工具解析器必须识别 JSON 字符串与转义，不能将参数字符串中的 `</tool_call>` 当作结束标记；工具 JSON 的 65,536 字符上限与流分块方式无关。错误只记录脱敏结构元数据，不自动修补 JSON、重发生成或执行无效工具。
  - 仅支持 `n=1`；不支持 `stop`/`logprobs`/`seed`/严格 `response_format`；采样器与 token 限制仅作为提示传递并在日志及响应 `warnings` 说明；不编造 token 用量或独立推理内容；无权限返回错误、不降级模型。

### Google Antigravity (`agy/`)
- **运行模式**：通过官方 `agy acp`（JSON-RPC 2.0 over stdio）+ `oauth-personal` 接入，下载与调用均复用已配置的上游 HTTP/SOCKS5 代理。
- **对话安全隔离**：每次会话使用空临时目录作为 `cwd`，**自动拒绝** `agy` 发来的内置文件/终端权限请求（`session/request_permission`）；外部 `tools` 复用受校验 `<tool_call>` 文本协议由客户端执行。
- **动态模型与思考能力**：
  - 模型 ID 与思考档位均从 ACP `configOptions` 动态发现，**不得维护模型名称白名单/内置黑名单，不得按名称后缀猜测能力**；支持独立思考等级的模型仅展示基础模型（旧固定档位 ID 仍可兼容请求但不重复展示）。
  - `/v1/models` 附带 `thinking`、`supportsReasoningEffort`、`toolCalling`、`vision`（支持思考时含 `reasoningEffortFormat: "chat-completions"`）；每次聊天选择模型后实时校验能力，不依赖缓存。
  - `reasoning_effort` 通过 ACP 原生设置传递，不再用提示词模拟；不支持的模型或档位返回 `400`，上游拒绝或未生效必须报错，**绝不静默降级或继续生成**。
  - 本地提示词保护上限 **8 Mi 字符**（HTTP 仍为 16 MiB），超限明确报错，不自动裁剪历史。
- **`agy-vscode-config` 命令**：直接查询 ACP（不要求网关运行、不发起聊天生成）；指定 `--output` 时仅更新 `Google Antigravity` / `customendpoint` 项，保留其他供应商，遇到重复同名供应商报错不覆盖；未配置 `antigravity.contextWindow` / `maxOutputTokens` 的安装保持默认 144000 / 128000 / 16000（避免升级静默涨预算），已配置时按配置写入（示例为 512000 / 496000 / 16000）；严格遵守 `antigravity.excludedModels`。

## 5. 网络检测与桌面 UI 约束

- **直连与 TUN 检测**：直连模式不继承系统/环境代理。`net_probe.py` 为后台只读检测（Windows 用 IP Helper API 查询 `1.1.1.1`/`129.0.0.1` 出站路由且不发包；Linux 读 `/proc/net/route` 与 `/sys/class/net`；macOS 限时调 `netstat`/`ifconfig` 并忽略空闲 `utun`），排除 Hyper-V/WSL/VMware/VirtualBox/Docker；采集失败显示「网络环境尚未确认」，不影响服务或保存配置。
- **UI 交互不变式**：
  - 定时状态轮询**绝不能覆盖**用户正在编辑的代理或监听表单；管理通道中断时禁用表单提交。
  - 停止服务、保存代理、保存监听端口、退出登录、禁用自启动、卸载等关键/危险操作前必须二次确认（退出登录与卸载默认选「否」）。
  - 代理测试不保存配置、不消耗推理额度（未登录测 GitHub 连通，登录后测 Copilot 权限与目录）；保存代理或监听配置立即热应用、不重启进程（监听失败需回滚旧配置与监听；停止状态仅保存不自动启动）。
  - 切换语言（简体中文 / English）需即时同步主窗口、已打开弹窗、托盘与确认框，并独立写入用户目录 `ui.json`。
  - 日志开关（`logging.enabled`）运行中热切换，不重启、不取消请求，关闭时保留已有日志文件。
- **安装、自启动与卸载**：
  - Windows Python 探测顺序：手动指定 → 已激活 Conda → Conda 安装目录 → `.conda/environments.txt` → 常见 Conda 路径 → PATH（不扫全盘，均需 3.11+）。
  - 自启动仅作用于当前用户（Windows `Run` 注册表、macOS `LaunchAgents`、Linux 桌面 XDG `autostart`、Linux 无界面 systemd 用户服务且不自动开 linger）。
  - 卸载仅清理本安装归属数据（含 M365 宿主注册检查归属，不覆盖/删除他人注册），明确报告权限/占用错误，不伪装删除运行中的自身目录，不碰系统 Python 或全局 pip 缓存。

## 6. 测试要求

```bash
python -m pip install -c constraints.txt -e ".[desktop]"
python -m unittest discover -s tests -v
```

- 测试**不得使用真实账号或调用计费模型**。
- Qt 测试须在离屏模式运行，重点保证状态轮询与设置对话框/表单编辑互不覆盖；无桌面依赖环境自动跳过 Qt 测试。
- 涉及安全边界、协议转换、代理切换、流式错误、归属清理的改动须补充或更新对应单元测试。
