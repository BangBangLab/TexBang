# TexBang 实验室多人协作与 Agent 平台指南

TexBang 基于 OmniTex / NextTex 构建，面向高校实验室和科研团队提供以下能力：

1. **邮箱绑定一次性邀请注册**：管理员填写成员邮箱生成一次性注册链接（可选通过 SMTP 自动发信），成员访问链接后设置昵称和密码完成注册；同一邮箱严格锁定，过期或使用后自动失效。
2. **站内多人实时协作与项目共享**：基于服务端权威 SQLite ACL（`owner` / `editor` / `viewer`）与 Yjs CRDT 实时同步。`viewer` 在 WebSocket 同步层强制只读；实时光标、批注与版本历史均记录真实成员身份。
3. **每用户隔离的 SSH 凭据与远端项目**：每位成员在站内生成专属 Ed25519 SSH 密钥并管理自己的远端服务器配置，完全不读取服务端 `~/.ssh` 或 `SSH_AUTH_SOCK`，避免密钥跨账号串用。
4. **原生 SSH / Coding Agent 协同接入**：为每个项目签发可吊销、按权限范围（`read` / `write` / `compile` / `comment`）隔离的 `tb_agt_*` token，支持 **Streamable HTTP MCP**、**REST Agent API** 以及零依赖 **stdio bridge**（`texbang/mcp_bridge.py`），远端服务器上的 Claude Code / Codex / OpenCode 修改文件后实时进入 Yjs CRDT 协同流并在编辑器展示实时 Agent Presence。
5. **多用户内置 Web Agent**：支持共享/私密多会话隔离、实验室统一 LLM 网关与成员个人 API Key 分层配置（单轮使用后立即清理，不跨用户泄露）、按角色和发起人校验权限卡片，以及对 SSH 绑定项目的可选远端脚本执行（需项目 owner 显式开启 `allowRemoteExec` 且每次弹出审批卡片）。
6. **生产级安全与运维**：Linux `bubblewrap` (`bwrap`) 编译/绘图脚本/HTML 转换沙箱、反向代理真实 IP 限流、全链路操作审计日志、SQLite WAL 在线快照与流式下载备份。

---

## 1. 环境准备与快速启动

推荐在 Linux 服务器（Ubuntu 22.04+ / Debian 12+）上以普通非 root 用户运行：

```bash
# 依赖：Python 3.11+, Node.js 20+, TeX Live (pdflatex / xelatex / latexmk), bubblewrap
sudo apt update
sudo apt install -y python3-venv texlive-full latexmk bubblewrap

# 克隆并安装 Python 与前端依赖
git clone https://github.com/BangBangLab/TexBang.git
cd TexBang
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cd frontend
npm ci
npm run build
cd ..
```

> **单进程约束**：TexBang 的内存项目会话与 Yjs CRDT 协同中心（`SyncHub`）运行在单进程事件循环中，请始终使用单 worker 启动，不要使用多 worker 模式。

---

## 2. 初始化管理员与成员邀请注册

### 2.1 创建首位管理员

使用内置管理工具 `./texbang-cli`（调用 `texbang_cli.py`）：

```bash
./texbang-cli init-admin --email admin@lab.edu --name "Lab Admin" --password "YourStrongPassword123"
```

也可以在首次启动服务后，打开服务端日志打印的初始化链接，在浏览器中完成首位管理员创建。

### 2.2 启动服务

```bash
.venv/bin/python -u server/run.py --host 127.0.0.1 --port 8450
```

### 2.3 邀请实验室成员

1. 管理员使用邮箱密码登录，点击项目列表右上角的 **Admin** 打开 **Lab administration** 面板。
2. 在 **Invites** 页签输入成员邮箱、角色（`member` / `admin`）与有效期（默认 72 小时），点击 **Create link**。
3. 系统生成邮箱锁定的一次性注册链接（`/register?token=...`）：
   - 若已在 **Settings** 页签配置 SMTP 服务器，系统会自动发送邀请邮件；
   - 未配置 SMTP 时，直接点击 **Copy** 复制链接发给对应成员即可。
4. 也可通过命令行生成邀请链接：

```bash
./texbang-cli invite --email student@lab.edu --role member --ttl-hours 72
```

---

## 3. 项目共享与权限模型

在项目卡片或编辑器顶栏点击 **Share** / **People**，项目 `owner` 或实验室 `admin` 可直接从实验室成员目录中搜索并添加协作者，支持三种角色：

| 角色 | 查看/编译/批注 | 编辑文件与 WebSocket 同步 | 内置 Web Agent 提问/审批 | 管理成员/Agent Token/SSH 绑定 |
| :--- | :---: | :---: | :---: | :---: |
| `viewer` | 可查看/下载 | 只读（WS 丢弃写更新） | 禁止 | 禁止 |
| `editor` | 允许 | 允许 | 允许（审批受发起人约束） | 禁止 |
| `owner` | 允许 | 允许 | 允许 | 允许 |

---

## 4. 隔离 SSH 密钥与远端服务器项目

1. 在新建/打开 SSH 项目弹窗中点击 **Manage keys & hosts...**。
2. 生成专属 Ed25519 密钥对，将展示的公钥追加到目标计算节点的 `~/.ssh/authorized_keys`。
3. 添加主机别名（Host / Port / Username / 关联密钥），点击 **Test** 验证连通性。
4. 所有 SSH/SFTP 连接均强制 `-F /dev/null`、`IdentitiesOnly=yes` 并剥离 `SSH_AUTH_SOCK`，私钥保存在隔离目录且权限为 `0600`，不同成员的密钥和主机列表完全隔离。

---

## 5. 原生接入 SSH / Coding Agent（MCP 与 REST）

在项目共享面板点击 **Connect SSH / Coding Agent...**，为某个远端 Coding Agent（例如运行在实验室 GPU 服务器 SSH 终端里的 Claude Code、Codex 或 OpenCode）签发项目级 `tb_agt_*` token，并选择最小权限范围（`read` / `write` / `compile` / `comment`）与有效期。

### 方式 A：Streamable HTTP MCP（推荐）

弹窗会自动生成可直接粘贴的 MCP JSON 配置，指向：

```text
https://<your-texbang-host>/api/mcp/<project_id>
Authorization: Bearer tb_agt_...
```

可用 MCP 工具包括：
- `texbang_list_files` / `texbang_read_file` / `texbang_edit_file`（写入同步进 Yjs CRDT 与版本历史）
- `texbang_compile` / `texbang_get_diagnostics`
- `texbang_list_comments` / `texbang_reply_comment`
- `texbang_report_presence`（在协作编辑器顶栏展示 Agent 正在查看或编辑的文件与行号）

### 方式 B：零依赖 stdio Bridge（适配仅支持 stdio MCP 的 CLI）

直接将仓库中的 `texbang/mcp_bridge.py` 复制到远端 SSH 服务器（仅依赖 Python 3 标准库，无需 pip 安装任何包）：

```bash
export TEXBANG_MCP_URL="https://texbang.lab.example/api/mcp/<project_id>"
export TEXBANG_AGENT_TOKEN="tb_agt_..."
python3 mcp_bridge.py
```

### 方式 C：REST Agent API

所有能力同时提供版本化 REST 接口（前缀 `/api/agent-api/v1/projects/<project_id>/`），便于自定义科研自动化脚本在跑完实验后自动更新论文表格、触发编译并回复审稿批注。

---

## 6. 多用户内置 Web Agent

- **共享与私密多会话**：在右侧对话栏顶部切换或新建 `[Shared]`（项目成员共享可见，每条提问标记提问人姓名）或 `[Private]`（仅创建者可见，SSE 事件与记录均与其他成员隔离）对话线程。
- **分层 LLM 配置**：
  1. 管理员可在 **Admin -> Settings** 配置实验室统一 OpenAI 兼容网关（Base URL / Model / API Key）；
  2. 成员可在 **Access** 面板中的 **Personal Web Agent API** 覆盖自己的个人端点与 API Key（仅用于本人单轮请求，结束后立即清除，绝不跨用户共享）。
- **权限卡片审批**：`viewer` 无权审批；私密会话仅发起人可审批；共享会话仅发起人、项目 `owner` 或实验室 `admin` 可审批。

---

## 7. 沙箱隔离、Nginx 反向代理与备份运维

### 7.1 `bubblewrap` 执行沙箱

TexBang 默认以 `auto` 模式启用 Linux `bubblewrap`（`bwrap`）沙箱，对 LaTeX 编译、Python 绘图脚本与 HTML 转换执行以下隔离：
- 仅读写挂载当前项目目录与对应构建/缓存目录，宿主 `$HOME`、`~/.ssh`、`texbang.db` 与其他项目目录在沙箱内完全不可见；
- 启用 `--unshare-pid --unshare-ipc --unshare-uts --unshare-net --die-with-parent`，隔离 `/proc` 与本地回环网络。

可通过环境变量 `TEXBANG_SANDBOX_MODE=strict|auto|off` 或 **Admin -> Settings** 调整策略，并在 **Admin -> Ops & Audit** 查看实时沙箱探测状态。

### 7.2 Nginx 反向代理与真实 IP 限流

参考 `deploy/nginx/tex.conf.example` 配置 HTTPS 反向代理（确保开启 WebSocket Upgrade、关闭 `proxy_buffering`，并透传 `X-Forwarded-For` 与 `X-Forwarded-Proto`）。随后在 **Admin -> Settings** 中确认 **Trusted proxies** 包含反向代理地址（默认 `127.0.0.1,::1`），以确保登录限流与审计日志记录真实客户端 IP。

### 7.3 审计日志与 SQLite 在线备份

- 在 **Admin -> Ops & Audit** 中可按分类（`auth.` / `admin.` / `project.` / `ssh.` / `agent.`）筛选查看安全审计记录。
- 支持零停机在线备份：
  - Web 后台一键创建服务端快照或直接下载 `.db` 文件；
  - 命令行定时任务备份：

```bash
./texbang-cli backup --output /var/backups/texbang/texbang-$(date +%F).db
```
