# Any Router 多账号自动签到

[![GitHub Actions](https://github.com/millylee/anyrouter-check-in/workflows/PR%20Quality%20Checks/badge.svg)](https://github.com/millylee/anyrouter-check-in/actions)
[![codecov](https://codecov.io/gh/millylee/anyrouter-check-in/branch/main/graph/badge.svg)](https://codecov.io/gh/millylee/anyrouter-check-in)
[![pre-commit.ci status](https://results.pre-commit.ci/badge/github/millylee/anyrouter-check-in/main.svg)](https://results.pre-commit.ci/latest/github/millylee/anyrouter-check-in/main)
[![Python Version](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![License](https://img.shields.io/github/license/millylee/anyrouter-check-in)](LICENSE)

多平台多账号自动签到，支持 NewAPI、OneAPI 及部分 sub2api 分支，目前内置支持 AnyRouter、AgentRouter、林夕、ChatflowsAI 与轻享AI，其它可根据文档进行摸索配置。

推荐搭配使用[Auo](https://github.com/millylee/auo)，支持任意 Claude Code Token 切换的工具。

**维护开源不易，如果本项目帮助到了你，请帮忙点个 Star，谢谢!**

用于 Any Router 网站多账号每日签到，实际奖励金额与签到日期以网站当前规则为准。

## 功能特性

- ✅ 多平台（兼容 NewAPI 与 OneAPI）
- ✅ 单个/多账号自动签到
- ✅ 多种机器人通知（可选）
- ✅ 绕过 WAF 限制

## 使用方法

### 1. Fork 本仓库

点击右上角的 "Fork" 按钮，将本仓库 fork 到你的账户。

### 2. 获取账号信息

AnyRouter 推荐在[安全设置](https://anyrouter.top/security)创建访问令牌（`nap_` 开头），配置为 `access_token`，无需邮箱密码、session 或 `api_user`。令牌需要允许读取用户信息、查询签到状态和执行签到；请根据创建页面的权限选项授权，并确认有效期。模型调用使用的 API Key 不能替代此访问令牌。脚本会通过浏览器处理 WAF，并在同一浏览器会话中通过 Bearer 认证查询 `/api/user/checkin` 当日状态并按需签到，不需要填写登录表单。

也支持 `email` 和 `password`：`email` 字段可填写用户名，脚本通过新版 `/sign-in` 登录并获取短期访问令牌。

**旧配置迁移**：新版 AnyRouter 已不再使用 `/api/user/sign_in` 与旧 `session + new-api-user` 认证。请把 GitHub Secret `ANYROUTER_ACCOUNTS` 中的 AnyRouter 账号改为访问令牌或邮箱/用户名密码配置。如果 `PROVIDERS` 曾覆盖 AnyRouter 的旧路径，也请删除这些覆盖，使用内置配置。

AgentRouter 等使用旧版会话认证的平台，也可继续配置：

1. **Cookies**: 用于身份验证
2. **API User**: 用于请求头的 new-api-user 参数（自己配置其它平台时该值需要注意匹配）

#### 获取 Cookies：

1. 打开浏览器，访问对应旧版平台（例如 [AgentRouter](https://agentrouter.org/)）
2. 登录你的账户
3. 打开开发者工具 (F12)
4. 切换到 "Application" 或 "存储" 选项卡
5. 找到 "Cookies" 选项
6. 复制所有 cookies

#### 获取 API User：

按照下方图片教程操作获得。

### 3. 设置 GitHub Environment Secret

1. 在你 fork 的仓库中，点击 "Settings" 选项卡
2. 在左侧菜单中找到 "Environments" -> "New environment"
3. 新建一个名为 `production` 的环境
4. 点击新建的 `production` 环境进入环境配置页
5. 点击 "Add environment secret" 创建 secret：
   - Name: `ANYROUTER_ACCOUNTS`
   - Value: 你的多账号配置数据

### 4. 多账号配置格式

支持单个与多个账号配置，可选 `name` 和 `provider` 字段：

```json
[
  {
    "name": "我的主账号",
    "access_token": "nap_your_access_token"
  },
  {
    "name": "备用账号",
    "provider": "agentrouter",
    "email": "account2@example.com",
    "password": "account2_password"
  }
]
```

**字段说明**：

- `access_token`：AnyRouter 安全设置生成的访问令牌，优先于邮箱密码和 cookies；认证失败时不会回退到其它凭据。仅适用于 `auth_mode: "bearer"` 的服务商
- `email` + `password`：浏览器登录方式，`email` 也可填写用户名；登录成功后自动获取 cookies、用户标识及新版访问令牌
- `cookies`：AgentRouter 等旧平台可使用 session cookies；AnyRouter 只能使用新版有效会话 cookies，通过 `/api/user/auth/refresh` 获取访问令牌。刷新会话会轮换 cookies，静态 Secret 不会自动更新，定时任务推荐使用访问令牌
- `api_user`：旧平台 session 登录时的 `new-api-user` 请求头；AnyRouter 不使用该请求头，邮箱密码登录均可省略
- `provider` (可选)：指定使用的服务商，默认为 `anyrouter`
- `name` (可选)：自定义账号显示名称，用于通知和日志中标识账号

**默认值说明**：

- 如果未提供 `provider` 字段，默认使用 `anyrouter`（向后兼容）
- 如果未提供 `name` 字段，会使用 `Account 1`、`Account 2` 等默认名称
- `anyrouter`、`agentrouter`、`linxi`、`chatflows` 与 `qingxiang` 的站点配置已内置，无需设置 `PROVIDERS`；账号的 `provider` 默认是 `anyrouter`，其他站点需要显式指定

以下 session cookies 与 api_user 获取步骤仅适用于 AgentRouter 等旧版平台。

通过 F12 工具，切到 Application 面板，拿到 session 的值，最好重新登录下，该值 1 个月有效期，但有可能提前失效，失效后报 401 错误，到时请再重新获取。

![获取 cookies](./assets/request-session.png)

通过 F12 工具，切到 Network 面板，可以过滤下，只要 Fetch/XHR，找到带 `New-Api-User`，这个值正常是 5 位数，如果是负数或者个位数，正常是未登录。

![获取 api_user](./assets/request-api-user.png)

### 5. 启用 GitHub Actions

1. 在你的仓库中，点击 "Actions" 选项卡
2. 如果提示启用 Actions，请点击启用
3. 找到 "AnyRouter 自动签到" workflow
4. 点击 "Enable workflow"

### 6. 测试运行

你可以手动触发一次签到来测试：

1. 在 "Actions" 选项卡中，点击 "AnyRouter 自动签到"
2. 点击 "Run workflow" 按钮
3. 确认运行

![运行结果](./assets/check-in.png)

## 执行时间

- 自动执行时间以仓库工作流中的 `schedule` 为准；AnyRouter 通过服务端返回的当日状态判断是否需要签到
- 你也可以随时手动触发签到

## 注意事项

- AnyRouter 请优先配置访问令牌；旧平台使用 cookies 时请同时确认 API User
- 可以在 Actions 页面查看详细的运行日志
- 支持部分账号失败，只要有账号成功签到，整个任务就不会失败
- AnyRouter 报 401 时请检查令牌是否过期或撤销，403 时请检查权限；会话刷新失败可改用访问令牌或邮箱/用户名密码。若网站要求额外验证，请先在官网处理
- 请求 200，但出现 Error 1040（08004）：Too many connections，官方数据库问题，目前已修复，但遇到几次了，详见 [#7](https://github.com/millylee/anyrouter-check-in/issues/7)

## 配置示例

### 基础配置

假设你有两个账号需要签到，不指定 provider 时默认使用 anyrouter：

```json
[
  {
    "email": "account1@example.com",
    "password": "account1_password"
  },
  {
    "email": "account2@example.com",
    "password": "account2_password"
  }
]
```

### 多服务商配置

如果你需要同时使用多个服务商（如 anyrouter 和 agentrouter）：

```json
[
  {
    "name": "AnyRouter 主账号",
    "provider": "anyrouter",
    "email": "account1@example.com",
    "password": "account1_password"
  },
  {
    "name": "AgentRouter 备用",
    "provider": "agentrouter",
    "cookies": {
      "session": "xyz789session"
    },
    "api_user": "user456"
  }
]
```

## 自定义 Provider 配置（可选）

默认情况下，`anyrouter`、`agentrouter`、`linxi`、`chatflows`、`qingxiang` 已内置配置，无需额外设置。如果你需要使用其他服务商，可以通过环境变量 `PROVIDERS` 配置：

### 林夕、ChatflowsAI、轻享AI（sub2api）账号配置

在 `ANYROUTER_ACCOUNTS` 中加入以下账号即可，也可以与 AnyRouter、AgentRouter 账号放在同一个数组中：

```json
[
  {
    "name": "Linxi",
    "provider": "linxi",
    "email": "your_email@example.com",
    "password": "your_password"
  },
  {
    "name": "ChatflowsAI",
    "provider": "chatflows",
    "email": "your_email@example.com",
    "password": "your_password"
  },
  {
    "name": "轻享AI",
    "provider": "qingxiang",
    "email": "your_email@example.com",
    "password": "your_password"
  }
]
```

GitHub Actions 将这个 JSON 数组填入 `production` 环境的 `ANYROUTER_ACCOUNTS` Secret。本地 `.env` 写成 `ANYROUTER_ACCOUNTS=[{"name":"Linxi","provider":"linxi","email":"your_email@example.com","password":"your_password"}]`。

三个站均通过 API 登录获取 Bearer 令牌，无需 cookies 或 `api_user`。也支持账号配置 `access_token`（优先于邮箱密码），但登录令牌有效期较短，定时任务推荐邮箱密码。程序先查询签到状态，未签到时提交一次并回读状态确认；遇到登录验证码、双因素认证或签到 Turnstile 时会提示失败，需要到网页处理。

| provider | 站点 | 签到协议 | 余额 |
| --- | --- | --- | --- |
| `linxi` | `https://k40.shengqainbang.cn` | `balance_pool`，`/api/v1/check-in` | 普通余额与免费余额 |
| `chatflows` | `https://ai.chatflowsai.com` | `chatflows`，`/api/checkin` | 单余额 |
| `qingxiang` | `https://gogo.aiqingxiang.xyz` | `single_balance`，`/api/v1/check-in` | 单余额 |

ChatflowsAI 每天北京时间 12:00 重置，程序以接口返回的当前周期状态判断是否需要签到。轻享AI 以接口的 `checked_in_today` 判断，不触发付费补签。奖励只读取签到接口返回值，接口未返回金额时不会根据余额差推算。林夕通知分别显示普通余额和免费余额；两个单余额站点仅显示签到前后余额。通知使用 17 个字符的横线分隔完整账号内容，账号名、余额和签到状态均包含在横线之间，相邻账号共用一条横线。其他 sub2api 分支需确认接口兼容后才能使用。

兼容该协议的其他站点可配置 `PROVIDERS`，并在账号中引用对应名称：

```json
{
  "custom_sub2api": {
    "type": "sub2api",
    "domain": "https://example.com",
    "auth_mode": "bearer",
    "login_api_path": "/api/v1/auth/login",
    "user_info_path": "/api/v1/auth/me",
    "sign_in_status_path": "/api/v1/check-in/status",
    "sign_in_path": "/api/v1/check-in"
  }
}
```

### 基础配置（仅域名）

大多数情况下，只需提供 `domain` 即可，其他路径会自动使用默认值：

```json
{
  "customrouter": {
    "domain": "https://custom.example.com"
  }
}
```

### 完整配置（自定义路径）

如果服务商使用了不同的 API 路径、请求头或需要 WAF 绕过，可以额外指定：

```json
{
  "customrouter": {
    "domain": "https://custom.example.com",
    "login_path": "/auth/login",
    "sign_in_path": "/api/checkin",
    "user_info_path": "/api/profile",
    "api_user_key": "New-Api-User",
    "bypass_method": "waf_cookies",
    "waf_cookie_names": ["acw_tc", "cdn_sec_tc", "acw_sc__v2"]
  }
}
```

**关于 `bypass_method`**：

- 不设置或设置为 `null`：直接使用用户提供的 cookies 进行请求（适合无 WAF 保护的网站）
- 设置为 `"waf_cookies"`：使用 CloakBrowser 打开浏览器获取 WAF cookies 后再进行请求（适合有 WAF 保护的网站）

> 注：`anyrouter`、`agentrouter`、`linxi`、`chatflows` 和 `qingxiang` 已内置默认配置，无需在 `PROVIDERS` 中配置

### 在 GitHub Actions 中配置

1. 进入你的仓库 Settings -> Environments -> production
2. 添加新的 secret：
   - Name: `PROVIDERS`
   - Value: 你的 provider 配置（JSON 格式）

**字段说明**：

- `domain` (必需)：服务商的域名
- `login_path` (可选)：浏览器登录页面路径，自定义平台默认为 `/login`
- `console_path` (可选)：浏览器登录后的验证页面，自定义平台默认为 `/console`
- `auth_mode` (可选)：`session`（默认）或 `bearer`（新版 NewAPI 认证及签到流程）
- `sign_in_path` (可选)：签到 API 路径，默认为 `/api/user/sign_in`
- `user_info_path` (可选)：用户信息 API 路径，默认为 `/api/user/self`
- `sub2api_protocol` (可选)：sub2api 分支协议，默认 `balance_pool`（林夕）；`single_balance` 对应轻享AI，`chatflows` 对应 ChatflowsAI。应在确认接口兼容后选用，路径仍需按站点配置
- `api_user_key` (可选)：API 用户标识请求头名称，默认为 `new-api-user`
- `bypass_method` (可选)：WAF 绕过方法
  - `"waf_cookies"`：使用 CloakBrowser 打开浏览器获取 WAF cookies 后再执行签到
  - 不设置或 `null`：直接使用用户 cookies 执行签到（适合无 WAF 保护的网站）
- `waf_cookie_names` (可选)：绕过 WAF 所需 cookie 的名称列表，`bypass_method` 为 `waf_cookies` 时必须设置

**配置示例**（完整）：

```json
{
  "customrouter": {
    "domain": "https://custom.example.com",
    "login_path": "/auth/login",
    "sign_in_path": "/api/checkin",
    "user_info_path": "/api/profile",
    "api_user_key": "x-user-id",
    "bypass_method": "waf_cookies"
  }
}
```

**内置配置说明**：

- `anyrouter`：
  - `login_path: "/sign-in"`、`console_path: "/profile"`
  - `auth_mode: "bearer"`（显式访问令牌、浏览器登录获取令牌，或使用新版会话 cookies 刷新令牌）
  - `bypass_method: "waf_cookies"`（需要先获取 WAF cookies，然后执行签到）
  - `sign_in_path: "/api/user/checkin"`（先 GET 查询 `stats.checked_in_today`，未签到时再 POST）
- `agentrouter`：
  - `bypass_method: "waf_cookies"`（需要获取 `acw_tc`）
  - `sign_in_path: null`（查询用户信息时自动签到）
  - `use_proxy: true`
- `linxi`：
  - `type: "sub2api"`、`auth_mode: "bearer"`
  - `login_api_path: "/api/v1/auth/login"`、`user_info_path: "/api/v1/auth/me"`
  - `sign_in_status_path: "/api/v1/check-in/status"`、`sign_in_path: "/api/v1/check-in"`
  - `use_proxy: false`，无需浏览器或 WAF cookies
- `chatflows`：
  - `type: "sub2api"`、`auth_mode: "bearer"`、`sub2api_protocol: "chatflows"`
  - `login_api_path: "/api/v1/auth/login"`、`user_info_path: "/api/v1/auth/me"`
  - `sign_in_status_path: "/api/checkin/status"`、`sign_in_path: "/api/checkin"`
  - `use_proxy: false`，无需浏览器或 WAF cookies
- `qingxiang`：
  - `type: "sub2api"`、`auth_mode: "bearer"`、`sub2api_protocol: "single_balance"`
  - 登录、用户信息与签到路径同林夕；单余额，签到请求无需验证码字段
  - `use_proxy: false`，无需浏览器或 WAF cookies

**重要提示**：

- `PROVIDERS` 是可选的，不配置则使用内置的 `anyrouter`、`agentrouter`、`linxi`、`chatflows` 和 `qingxiang`
- 自定义的 provider 配置会覆盖同名的默认配置

## 代理配置（可选）

内置的 `agentrouter` 默认 `use_proxy: true`。如果你的运行环境访问该平台不稳定，可以在 GitHub Actions 中配置 mihomo 订阅代理。

在仓库 Settings -> Environments -> production -> Environment secrets 中添加：

- `PROXY_SUBSCRIPTION_URL`：Clash/Mihomo 订阅链接。设置后，workflow 会运行 `scripts/setup_mihomo_proxy.sh`，启动本地代理并写入 `CHECKIN_PROXY_URL`。

本地运行时也可以直接使用已有代理：

```bash
CHECKIN_PROXY_URL=http://127.0.0.1:7890
PROVIDERS={"agentrouter":{"use_proxy":true}}
```

如果使用订阅脚本，默认会用 `https://www.google.com/generate_204` 测试代理连通性；也可以通过 `PROXY_TEST_URL` 覆盖。

## 开启通知

脚本支持多种通知方式，可以通过配置以下环境变量开启，如果 `webhook` 有要求安全设置，例如钉钉，可以在新建机器人时选择自定义关键词，填写 `AnyRouter`。

### 邮箱通知(STMP)

- `EMAIL_USER`: 发件人邮箱地址/STMP 登录地址
- `EMAIL_PASS`: 发件人邮箱密码/授权码
- `EMAIL_SENDER`: 邮件显示的发件人地址(可选，默认: EMAIL_USER)
- `CUSTOM_SMTP_SERVER`: 自定义发件人 SMTP 服务器(可选)
- `EMAIL_TO`: 收件人邮箱地址

### 钉钉机器人

- `DINGDING_WEBHOOK`: 钉钉机器人的 Webhook 地址

### 飞书机器人

- `FEISHU_WEBHOOK`: 飞书机器人的 Webhook 地址

### 企业微信机器人

- `WEIXIN_WEBHOOK`: 企业微信机器人的 Webhook 地址

### PushPlus 推送

- `PUSHPLUS_TOKEN`: PushPlus 的 Token

### Server 酱

- `SERVERPUSHKEY`: Server 酱的 SendKey

### Telegram Bot

- `TELEGRAM_BOT_TOKEN`: Telegram Bot 的 Token
- `TELEGRAM_CHAT_ID`: Telegram Chat ID

### Gotify 推送

- `GOTIFY_URL`: Gotify 服务的 URL 地址（例如: https://your-gotify-server/message）
- `GOTIFY_TOKEN`: Gotify 应用的访问令牌
- `GOTIFY_PRIORITY`: Gotify 消息优先级 (1-10, 默认为 9)

### Bark 推送

- `BARK_KEY`: Bark 应用的 Key（APP 打开时即可看到）
- `BARK_SERVER`: 自建 Bark 服务器地址 (可选，默认: https://api.day.app)

配置步骤：

1. 在仓库的 Settings -> Environments -> production -> Environment secrets 中添加上述环境变量
2. 每个通知方式都是独立的，可以只配置你需要的推送方式
3. 如果某个通知方式配置不正确或未配置，脚本会自动跳过该通知方式

## 故障排除

如果签到失败，请检查：

1. 账号配置格式是否正确
2. cookies 是否过期
3. API User 是否正确
4. 网站是否更改了签到接口
5. 查看 Actions 运行日志获取详细错误信息

## 本地开发环境设置

如果你需要在本地测试或开发，请按照以下步骤设置：

```bash
# 安装所有依赖
uv sync --dev

# 安装 CloakBrowser 浏览器
uv run python -m cloakbrowser install
# 如需使用本地浏览器，可设置 CLOAKBROWSER_BINARY_PATH=/path/to/browser

# 创建 .env 文件并配置（注意：JSON 必须是单行格式）
# 示例：
# ANYROUTER_ACCOUNTS=[{"name":"账号1","email":"your@email.com","password":"your_password"}]
# PROVIDERS={"agentrouter":{"domain":"https://agentrouter.org"}}
# PROXY_SUBSCRIPTION_URL=https://example.com/sub?token=xxx
# CHECKIN_PROXY_URL=http://127.0.0.1:7890

# 运行签到脚本
uv run checkin.py
```

## 测试

```bash
uv sync --dev

# 浏览器相关测试或本地登录可安装 CloakBrowser，或设置 CLOAKBROWSER_BINARY_PATH 指向本地浏览器
uv run python -m cloakbrowser install

# 运行测试
uv run pytest tests/

# 查看测试覆盖率
uv run pytest tests/ --cov=. --cov-report=html
```

## 贡献指南

欢迎贡献代码！在提交 Pull Request 之前，请阅读[贡献指南](CONTRIBUTING.md)。

### 代码质量

本项目使用以下工具确保代码质量：

- **Ruff**: 代码风格检查和格式化
- **MyPy**: 静态类型检查
- **Bandit**: 安全漏洞扫描
- **Pytest**: 自动化测试
- **pre-commit**: Git 提交前自动检查

所有 Pull Request 会自动运行以下检查：

- ✅ 代码风格检查（Ruff Lint & Format）
- ✅ 类型检查（MyPy）
- ✅ 安全扫描（Bandit）
- ✅ 测试运行（Pytest）
- ✅ 测试覆盖率报告（Codecov）

### 本地开发

```bash
# 安装开发依赖
uv sync --dev

# 安装 pre-commit 钩子
uv run pre-commit install

# 运行代码检查
uv run ruff check .
uv run ruff format .
uv run mypy .
uv run bandit -r . -c pyproject.toml

# 运行测试
uv run pytest tests/ --cov=.
```

## 免责声明

本脚本仅用于学习和研究目的，使用前请确保遵守相关网站的使用条款.
