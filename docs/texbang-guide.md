# TexBang 实验室多人协作与 Agent 平台指南

TexBang 面向高校实验室和科研团队提供以下能力：

1. **邮箱绑定一次性邀请注册**：管理员填写成员邮箱生成一次性注册链接（可选通过 SMTP 自动发信），成员访问链接后设置昵称和密码完成注册；同一邮箱严格锁定，过期或使用后自动失效。
2. **站内多人实时协作与项目共享**：基于服务端权威 SQLite ACL（`owner` / `editor` / `viewer`）与服务端托管的 Yjs CRDT 实时同步。`viewer` 在 WebSocket 同步层强制只读；实时光标、批注与版本历史均记录真实成员身份。
3. **每用户隔离的 SSH 凭据与远端项目**：每位成员在站内生成专属 Ed25519 SSH 密钥并管理自己的远端服务器配置，支持可选 SHA-256 主机公钥指纹固定（`hostKeyFingerprint`），完全不读取服务端 `~/.ssh` 或 `SSH_AUTH_SOCK`，避免密钥跨账号串用。
4. **原生 SSH / Coding Agent 协同接入**：为每个项目签发可吊销、按权限范围（`read` / `write` / `compile` / `comment`）隔离的 `tb_agt_*` token，支持 **Streamable HTTP MCP**、**REST Agent API** 以及零依赖 **stdio bridge**（`texbang/mcp_bridge.py`），远端服务器上的 Claude Code / Codex / OpenCode 修改文件后实时进入 Yjs CRDT 协同流并在编辑器展示实时 Agent Presence。
5. **沙箱化多 Harness Coding Agent**：原生探测并隔离运行 **CodeX**、**Agy**、**Claude Code**（右侧或底部图形对话与原生终端）与 **DSH**（同源嵌入原生 WebUI iframe，支持单实例 16 项目与 24h 闲置回收）；每位成员完全独立配置账号登录或自定义 API Key / Base URL（Fernet 加密存储）；默认全自动 YOLO 模式运行于 `bubblewrap` 降权沙箱（`root` 部署强制 `--unshare-user --uid 1000 --gid 1000 --cap-drop ALL`）；项目记忆、写作风格与可复用命令自动同步至 `AGENTS.md`、`CLAUDE.md`（引用 `@AGENTS.md`）、`.agents/skills/` 与 `.claude/commands/`。
6. **生产级安全与运维**：静态敏感配置采用 Fernet 加密（外部 `0600` `.secret.key` 与数据库分离存储）、Linux `bubblewrap` (`bwrap`) 编译/绘图脚本/HTML 转换沙箱、反向代理真实 IP 限流、全链路操作审计日志、SQLite WAL 在线快照与流式下载备份。

---

## 1. 环境准备与快速启动

推荐在 Linux 服务器（Ubuntu 22.04+ / Debian 12+）上以普通非 root 用户运行：

```bash
# 依赖：Python 3.10+, Node.js 20+, TeX Live (pdflatex / xelatex / latexmk), bubblewrap
sudo apt update
sudo apt install -y python3-venv texlive-full latexmk bubblewrap

# Linux (Ubuntu/Debian) 注册 TeX Live 字体给 fontconfig，避免 xelatex/fontspec 找不到 Fandol/XITS 等字体
sudo tee /etc/fonts/conf.d/09-texlive-fonts.conf >/dev/null <<'EOF'
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>/usr/share/texlive/texmf-dist/fonts/opentype</dir>
  <dir>/usr/share/texlive/texmf-dist/fonts/truetype</dir>
</fontconfig>
EOF
sudo fc-cache -f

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

> **单进程约束**：TexBang 的内存项目会话与 Yjs CRDT 协同中心（`SyncHub`）运行在单进程事件循环中，请始终使用单 worker 启动，不要使用多 worker 模式。整机跨项目并发编译上限默认为 CPU 核数的一半，可通过 `NEXTTEX_MAX_BUILDS` 环境变量调整（自动限制在 `1..CPU核数` 之间）。

---

## 2. 初始化管理员、CLI 工具与成员邀请注册

### 2.1 创建首位管理员

有两种方式初始化首位实验室管理员：

**方式 1：命令行初始化**（调用 `texbang_cli.py`）：

```bash
./texbang-cli init-admin --email admin@lab.edu --name "Lab Admin" --password "YourStrongPassword123"
```

**方式 2：浏览器 `/bootstrap` 引导页**：

若数据库中尚无任何用户，首次启动服务时服务端会自动生成一次性的高熵启动令牌写入状态目录 `bootstrap.token`（权限 `0600`，也可通过 `TEXBANG_BOOTSTRAP_TOKEN` 预设），并在启动日志中打印类似如下地址：

```text
  Setup      http://127.0.0.1:8450/bootstrap?token=...
```

打开该链接即可在浏览器中完成首位管理员创建；创建完成后令牌立即失效，`/bootstrap` 页面不再接受注册。

### 2.2 启动服务

```bash
.venv/bin/python -u server/run.py --host 127.0.0.1 --port 8450
```

`server/run.py` 支持的参数包括：
- `--host`：监听地址（默认 `127.0.0.1`，也可通过 `TEXBANG_HOST` 指定）
- `--port`：监听端口（默认 `8450`）
- `--instance`：命名实例标识（等价于 `NEXTTEX_INSTANCE`）
- `--version`：打印版本号与当前 git 提交后退出
- `--report`：输出脱敏诊断报告后退出
- `--log-to-state`：将标准输出与错误日志追加写入状态目录的 `server.log` 与 `server.err.log`
- `--allow-self-register`：在部署启动时开启非管理员成员邮箱自助注册（等价于 `TEXBANG_ALLOW_SELF_REGISTER=1`，启动后锁定不可在线修改，需配合 SMTP 发信）
- `--ssh-port`：开启内置隔离 Git over SSH 服务并监听指定非特权 TCP 端口（如 `2222`，等价于 `TEXBANG_SSH_PORT`）
- `--ssh-host`：内置隔离 Git over SSH 服务绑定的地址（默认 `0.0.0.0`，等价于 `TEXBANG_SSH_HOST`）

### 2.3 邀请实验室成员与 CLI 子命令

1. 管理员使用邮箱密码登录，点击项目列表右上角的 **Admin** 打开 **Lab administration** 面板。
2. 在 **Invites** 页签输入成员邮箱、角色（`member` / `admin`）与有效期（默认 72 小时），点击 **Create link**。
3. 系统生成邮箱锁定的一次性注册链接（`/register?token=...`）：
   - 若已在 **Settings** 页签配置 SMTP 服务器，系统会自动发送邀请邮件；
   - 未配置 SMTP 时，直接点击 **Copy** 复制链接发给对应成员即可。
4. 也可通过 `./texbang-cli` 管理的全部 4 个子命令进行日常运维：

```bash
# 创建首位管理员
./texbang-cli init-admin --email admin@lab.edu --name "Lab Admin"

# 生成邮箱绑定一次性注册链接
./texbang-cli invite --email student@lab.edu --role member --ttl-hours 72

# 列出所有已注册实验室用户与角色状态
./texbang-cli list-users

# 零停机在线快照备份 SQLite 数据库
./texbang-cli backup --output /var/backups/texbang/texbang-$(date +%F).db
```

### 2.4 部署时开放成员邮箱自助注册（可选，启动后不可修改）

如果希望实验室或团队成员无需管理员逐一邀请即可自行注册**非管理员 (`member`)** 账号，可在部署启动时开启开放注册：

- 在 `.env` / systemd `EnvironmentFile` 中设置 `TEXBANG_ALLOW_SELF_REGISTER=1`，或在启动命令追加 `--allow-self-register`。
- 该策略在进程启动时读取并锁定，**部署后不可通过 Web 后台或 API 修改**；如需切换请更新部署配置并重启服务。
- 开启后，登录页显示 **注册新账号**。用户在 `/signup` 填写邮箱，
  通过 24 小时内有效的一次性链接注册普通成员账号。发送链接需要配置 SMTP。
- 只有管理员邀请会在注册表单中标明身份。链接已失效时，请重新获取链接。

---

## 3. 项目共享与权限模型

在项目卡片或编辑器顶栏点击 **Share** / **People**，项目 `owner` 可直接从实验室成员目录中搜索并添加协作者，支持三种角色。所有用户（包括实验室 `admin`）在项目列表、编辑接口与 Git over SSH 中均严格按显式项目成员身份隔离，无法查看或访问未共享给自己的他人项目：

| 角色 | 查看/编译/批注 | 编辑文件与 WebSocket 同步 | 内置 Web Agent 提问/审批 | 管理成员/Agent Token/SSH 绑定 |
| :--- | :---: | :---: | :---: | :---: |
| `viewer` | 可查看/下载 | 只读（WS 丢弃写更新） | 禁止 | 禁止 |
| `editor` | 允许 | 允许 | 允许（审批受发起人约束） | 禁止 |
| `owner` | 允许 | 允许 | 允许 | 允许 |

---

## 4. 双向隔离 SSH：本机 Git 推送与校园网服务器项目

TexBang 提供两套完全隔离、零宿主机系统账号暴露的 SSH 能力，并在「管理密钥与主机」弹窗中内置支持 Windows (PowerShell) / macOS / Linux 三端切换的图文教程：

### 4.1 本机 Git over SSH 推送（适用于无固定 IP 的个人笔记本）

1. 部署时设置 `TEXBANG_SSH_PORT=2222`（可选配置 `TEXBANG_SSH_PUBLIC_HOST` 与 `TEXBANG_SSH_PUBLIC_PORT` 覆盖公网映射域名/端口；未配置时网页自动取当前浏览器访问的域名或 IP）。
2. 成员在「管理密钥与主机 -> 本机 Git 推送」上传自己笔记本的 OpenSSH 公钥（通过 `/api/ssh/client-keys` 管理，并可通过 `/api/ssh/git-info` 查询服务端口与 Ed25519 主机指纹）。
3. 先在 TexBang 网页端新建目标项目，在项目「共享」面板复制专属地址 `ssh://texbang@<host>:<port>/<project_id>.git` 或 `git clone` 命令。
4. 内置隔离 SSH 服务（`server/git_ssh_server.py`）禁止密码认证、Shell、PTY、端口转发与 SFTP，仅白名单放行 `git-upload-pack`（只读：`viewer` 及以上）和 `git-receive-pack`（写入：仅 `editor`/`owner`），推送前自动将网页未提交改动整理为快照并拒绝非 fast-forward 覆盖，推送后自动将变更折入 Yjs CRDT、触发单次编译并更新最近使用时间。

### 4.2 校园网固定 IP 服务器 SSH 文件夹双向同步

1. 在「其他方式 -> 打开 SSH 文件夹」中点击 **前往管理密钥与主机**（或切至「校园网服务器」标签页）。
2. 生成专属 Ed25519 密钥对，点击左下角 **图文教程** 可直接复制已嵌入真实公钥的一键命令，在校园网固定 IP 服务器终端执行以写入 `~/.ssh/authorized_keys` 并回显用户名与 IP。
3. 添加主机别名（Host / Port / Username / 关联密钥），并可选填入 `hostKeyFingerprint`（格式如 `SHA256:...`）固定目标服务器 SSH 主机公钥指纹，防范中间人攻击；点击 **测试连接** 验证连通性。
4. 所有出站 SSH/SFTP 连接均强制 `-F /dev/null`、`IdentitiesOnly=yes` 并剥离 `SSH_AUTH_SOCK`，私钥保存在隔离目录且权限为 `0600`，不同成员的密钥和主机列表完全隔离。

---

## 5. 原生接入 SSH / Coding Agent（MCP 与 REST）

在项目共享面板点击 **Connect SSH / Coding Agent...**，为某个远端 Coding Agent（例如运行在实验室 GPU 服务器 SSH 终端里的 Claude Code、Codex 或 OpenCode）签发项目级 `tb_agt_*` token，并选择最小权限范围（`read` / `write` / `compile` / `comment`）与有效期。

### 方式 A：Streamable HTTP MCP（推荐）

弹窗会自动生成可直接粘贴的 MCP JSON 配置，指向：

```text
https://<your-texbang-host>/api/mcp/<project_id>
Authorization: Bearer tb_agt_...
```

服务端 `texbang/mcp_server.py` 提供全部 11 个 MCP 工具：

| 工具名 | 所需 Scope | 说明 |
| :--- | :---: | :--- |
| `texbang_list_files` | `read` | 列出协同 LaTeX 项目中的所有文件与目录 |
| `texbang_read_file` | `read` | 读取项目文件的实时 Yjs CRDT 文本（含协作者未保存的输入） |
| `texbang_edit_file` | `write` | 以精确匹配或行范围直接写入实时 CRDT 文档，保留协作者光标并写入版本历史 |
| `texbang_write_file` | `write` | 通过协同存储新建或覆盖项目中的文本文件 |
| `texbang_compile` | `compile` | 触发或加入当前 LaTeX 构建并返回编译结果与诊断 |
| `texbang_get_diagnostics` | `read` | 读取最新一次 LaTeX 构建的诊断列表与通俗错误解释 |
| `texbang_list_comments` | `read` | 列出稿件中未解决与已解决的锚定批注线程 |
| `texbang_reply_comment` | `comment` | 以当前 Agent 身份回复指定批注线程 |
| `texbang_list_highlights` | `read` | 读取框选、评论、元素信息及带行号的 LaTeX 片段 |
| `texbang_complete_highlight` | `write` | 根据新源码范围将指定版本的用户框替换为绿色 Agent 框 |
| `texbang_report_presence` | `read` | 在协作编辑器顶栏广播当前 Agent 正在查看或编辑的文件、行号与动作状态 |

### 框选与修订

- 在 LaTeX 编辑器选中文字后点「添加批注」或按 **Ctrl+Alt+M**。也可以点击预览栏的框选按钮，
  把鼠标移到源码区，用笔刷拖选。连续标记时可以在源码和预览之间切换操作。
  源码高亮严格保留选区，包括空格、换行和注释。只选中半个单词或公式时不会扩选。
  能在预览中准确定位的内容会同步显示。其余内容仍可在源码中批注并交给 Agent。
- 在预览中按住 **H** 拖动，松开 H 即可给最后一个框写评论。单击框选按钮只画一次，
  双击可锁定，再单击退出。当前版面会保留拖出的矩形，拖动边或角可调整范围。
  切换预览或重新编译后，框会跟随对应的 LaTeX 内容。跨页时可能分成多个框。
- 单独圈住行内公式可选中完整公式。把文字和公式一起圈住时，Agent 读到的是
  连续的 LaTeX 原文，包括公式定界符和转义符，例如 `效果提升了 $x\%$`。
- 框选毕设模板里的行内代码时，Agent 会读到完整的 `\clist` 命令。和两侧文字
  一起圈住时，会保留完整片段，例如 `脚注可通过 \clist{\footnote{}} 自动编号生成`。
  同样支持 `\verb`、`\lstinline` 和 `\mintinline`。拖动到相邻全角标点的中心，
  才会把这个标点一起选中。
- 悬停查看并编辑评论。点击评论框下的 **+**，输入常用指令，按回车或点到输入框外
  即可保存，按 Esc 取消。每个账号可跨项目使用最多 20 条预设，每条最多 100 个字符。
  长指令只显示开头，悬停可看全文。点击预设在光标处插入全文，选中评论文字时则替换
  选中部分。点击预设自己的 × 删除这条预设。
- 首条批注自动保存，按 **Ctrl+Enter** 立即提交并收起。留空后点到外面或按 Esc
  仍然保留高亮。单击行号旁图标或批注文字可查看对话。回复需要点击「回复」或按
  **Ctrl+Enter** 发送。选中连续的一段源码时还能提出修改建议。采纳前会校验原文。
- LaTeX 批注默认为黄色，纳入 `revise`。在「更多」菜单中勾选「仅用于讨论」
  后显示为蓝色，可随时切回。其他文件的批注只用于讨论。讨论可供获授权的协作
  Agent 阅读和回复。生成审稿回复信时只使用有文字、定位有效且未解决的讨论。
- 左侧批注面板按文件和行号排列。可筛选待处理、已修改或讨论，点击条目可定位到
  源码和当前预览。原文已删除时，可展开查看原摘录，点击「重新定位」后重新选取。
- 点击评论右侧的 × 清除自己的本轮批注。右键用户标记可连同评论删除。
  有其他协作者发言时，只有作者或项目所有者可以确认删除。刚创建高亮时按一次
  **Ctrl+Z** 可撤销整次操作。输入评论或编辑正文时，优先撤销文字编辑。
- 同一主文档的源码、PDF、HTML 和独立阅读窗口共享标记。高亮保存在项目数据库中。
  源码改变后会重新定位。若位置无法确认，可在预览中重新框选绑定。
- 用 `revise` 指令处理项目中的框选。空评论也会保留，方便用一条指令描述多个框。
  Agent 收到纯文本信息，位置按 1 起算，结束列不包含在范围内。长片段给出首尾各五行。
  目录项会指向对应的章节标题。若文字由模板生成且没有唯一可编辑的原文，
  Agent 会收到生成命令和框内的文字。最终检查以编译后的 PDF 为准，HTML 仅辅助阅读。
- Agent 完成后调用工具提交改动范围和原标记版本，可附上评论。
  绿框按完整段落、公式、表格或图片标出修改位置，方便对照阅读。
  同一段内的多处修改可合并标记，跨页或分栏时可分别显示。
  右键绿框接收或添加新评论，添加评论会立即开启新一轮修改，保留之前的对话。
  对号按钮接收当前主文档全部绿框。接收后批注移入「已解决」，可展开历史并重新打开。
  接收和撤销接收都不会改写 LaTeX。

### 方式 B：零依赖 stdio Bridge（适配仅支持 stdio MCP 的 CLI）

直接将仓库中的 `texbang/mcp_bridge.py` 复制到远端 SSH 服务器（仅依赖 Python 3 标准库，无需 pip 安装任何包）：

```bash
export TEXBANG_MCP_URL="https://texbang.lab.example/api/mcp/<project_id>"
export TEXBANG_AGENT_TOKEN="tb_agt_..."
python3 mcp_bridge.py
```

### 方式 C：REST Agent API

所有能力同时提供版本化 REST 接口（例如 `/api/agent-api/v1/projects/{project_id}/files`、`/api/agent-api/v1/projects/{project_id}/edit`、`/api/agent-api/v1/projects/{project_id}/compile`），便于科研自动化脚本在实验完成后自动更新论文表格、触发编译并回复审稿批注。

---

## 6. 沙箱化多 Harness Coding Agent 与上下文同步

- **四大主流 Harness 原生探测与按用户隔离**：
  - TexBang 按固定顺序支持 **CodeX**、**Agy**、**Claude Code**、**DSH** 以及**不使用助手**（纯手动模式），仅自动探测部署账号下已安装的外部 CLI 二进制，不内置捆绑。
  - 每位成员独立管理自己的鉴权方式与计费账户：CodeX 与 Claude Code 支持沙箱终端账号登录或自定义 API Key / Base URL / Model；Agy 支持沙箱终端账号登录；DSH 支持自定义 API Key / Base URL / Model（所有凭据经 Fernet 加密存储）。
- **沙箱降权与终端/WebUI 体验**：
  - 在多人部署中，Codex、Claude Code 的 API Key 配置和 agy 的账号配置支持统一图形对话。Codex 和 Claude Code 订阅账号可使用原生终端。单机版 Codex 也支持账号登录后使用图形界面。
  - 图形对话默认「自动」允许工具请求，可能直接改文件、执行命令。点击输入框左下角切换成「询问」后，由你处理助手发来的权限请求。两种模式都会保留需要你回答的问题。模型与推理强度分别选择，可选档位由助手提供。
  - 点击输入框下方的标题切换已打开的会话。点标题旁的「＋」或菜单中的「在当前窗口新建会话」，原对话会收入历史，草稿、附件、模式、模型和推理强度会保留。请先完成或停止当前操作。
  - 点击顶部助手名称右侧的「↗」可选择助手并打开独立窗口。每个项目最多同时打开 4 个窗口，开满后仍可在当前窗口新建会话。切换窗口保留草稿与后台任务，刷新页面可恢复仍在运行的会话。
  - 在标题栏切换图形对话与终端时，助手会用原生会话 ID 续接上下文。请先完成或停止当前操作。切回图形对话时可看到终端中的提问和回答，未发送的图形界面草稿也会保留。
  - 在会话菜单或终端标题栏打开「历史会话」，可以搜索标题、只读查看记录或继续对话。4 个窗口的限制仅适用于同时打开的窗口。关闭窗口、空闲 24 小时、撤权或服务重启都会保留历史。窗口关闭后，未发送的草稿会丢失。
  - 历史按用户和项目分别保存在实例状态目录的 `harness-history/` 下。备份时请一并保存，限制备份的访问权限。只有拥有该项目编辑权限的本人可以查看。原生会话不可用时仍能查看已保存的消息。
  - CodeX、Agy、Claude Code 以默认免审批（YOLO / Auto）模式运行在 `bubblewrap` 隔离终端中，仅暴露当前项目目录；`root` 下运行强制 Fail-Closed 降权（`--unshare-user --uid 1000 --gid 1000 --cap-drop ALL`）。支持右侧栏或底部类 VS Code 停靠，拖拽调宽与切换停靠位置不重启会话，并内置剪贴板图片粘贴与 OSC 52 复制。
  - DSH 通过同源鉴权代理直接嵌入 **DSH 原生 WebUI**（支持一键重启与独立标签页打开，支持最多 16 个活跃项目实例与 24 小时闲置回收）。
  - 可通过 `TEXBANG_HARNESS_PROXY` 与 `TEXBANG_HARNESS_PROXY_PROVIDERS` 配置按 Harness 分流的代理（如 Mihomo）。
- **跨 Harness 通用上下文与命令同步**：
  - 在助手面板点击**上下文**编辑项目记忆、模板与格式规范、写作风格、参考资料与可复用命令，保存后自动创建并更新 `AGENTS.md`，同时让 `CLAUDE.md` 引用 `@AGENTS.md`；可复用命令同步生成到 `.agents/skills/` 与 `.claude/commands/`，确保四大 Harness 共享一致的论文规范。

---

## 7. 加密存储、沙箱隔离、反向代理与备份运维

### 7.1 静态密钥加密（Fernet）

SMTP 密码、实验室 LLM 网关 API Key 与用户个人 API Key 均通过 `texbang/crypto.py`（Fernet 对称认证加密）密文存入 `texbang.db`。主密钥默认保存在状态目录外的独立 `0600` 文件 `.secret.key`（或由 `TEXBANG_SECRET_KEY` 环境变量注入），从而确保导出的 `.db` 备份文件不包含可逆的明文凭据。

> **运维提醒**：请将 `.secret.key`（或 `TEXBANG_SECRET_KEY`）与数据库快照**分开安全备份**。丢失加密密钥会导致已保存的加密 API Key / SMTP 密码需要重新配置。

### 7.2 `bubblewrap` 执行沙箱

TexBang 默认以 `auto` 模式启用 Linux `bubblewrap`（`bwrap`）沙箱，对 LaTeX 编译、Python 绘图脚本与 HTML 转换执行以下隔离：
- 仅读写挂载当前项目目录与对应构建/缓存目录，宿主 `$HOME`、`~/.ssh`、`texbang.db` 与其他项目目录在沙箱内完全不可见；
- 启用 `--unshare-pid --unshare-ipc --unshare-uts --unshare-net --die-with-parent`，隔离 `/proc` 与本地回环网络。

可通过环境变量 `TEXBANG_SANDBOX_MODE=strict|auto|off` 或 **Admin -> Settings** 调整策略，并在 **Admin -> Ops & Audit** 查看实时沙箱探测状态。

### 7.3 Nginx 反向代理与真实 IP 限流

参考 `deploy/nginx/tex.conf.example` 配置 HTTPS 反向代理（确保开启 WebSocket Upgrade、关闭 `proxy_buffering`，并透传 `X-Forwarded-For` 与 `X-Forwarded-Proto`）。随后在 **Admin -> Settings** 中确认 **Trusted proxies** 包含反向代理地址（默认 `127.0.0.1,::1`，也可通过 `TEXBANG_TRUSTED_PROXIES` 预设），以确保邀请链接域名构建、登录限流与审计日志均使用可信来源。

### 7.4 审计日志与 SQLite 在线备份

- 在 **Admin -> Ops & Audit** 中可按分类（`auth.` / `admin.` / `project.` / `ssh.` / `agent.`）筛选查看安全审计记录。
- 支持零停机在线备份：
  - Web 后台一键创建服务端快照或直接下载 `.db` 文件；
  - 命令行定时任务备份（`./texbang-cli backup --output /var/backups/texbang/texbang-$(date +%F).db`）。

---

## 8. 环境变量参考

| 环境变量 | 说明 |
| :--- | :--- |
| `TEXBANG_HOST` | 服务端默认监听地址（`--host` 优先级更高，默认 `127.0.0.1`） |
| `TEXBANG_STATE_DIR` | 覆盖实验室状态目录（存放 `texbang.db`、`.secret.key`、隔离 SSH 密钥与备份） |
| `TEXBANG_SECRET_KEY` | 覆盖 Fernet 加密主密钥（优先于状态目录的 `.secret.key`） |
| `TEXBANG_BOOTSTRAP_TOKEN` | 预设首次启动 `/bootstrap` 页面的一次性管理员初始化令牌 |
| `TEXBANG_ALLOW_SELF_REGISTER` | 部署时是否开放非管理员邮箱自助注册（`1`/`true` 开启，默认关闭，运行期不可修改，需配合 SMTP） |
| `TEXBANG_SSH_PORT` | 内置隔离 Git over SSH 服务监听端口（如 `2222`，默认 `0` 不开启） |
| `TEXBANG_SSH_HOST` | 内置隔离 Git over SSH 服务绑定地址（默认 `0.0.0.0`） |
| `TEXBANG_SSH_PUBLIC_HOST` | 覆盖展示给用户的 Git over SSH 主机名/IP（留空时自动取浏览器当前访问的域名/IP） |
| `TEXBANG_SSH_PUBLIC_PORT` | 覆盖展示给用户的 Git over SSH 外部映射端口（如公网端口映射与本机端口不同时使用） |
| `TEXBANG_SANDBOX_MODE` | `bubblewrap` 沙箱模式覆盖：`strict` / `auto` / `off`（`root` 下运行外部 Harness 强制 Fail-Closed 启用沙箱） |
| `TEXBANG_HARNESS_PROXY` | 外部 Coding Harness 专用代理地址（如 `http://127.0.0.1:17891`，默认为空） |
| `TEXBANG_HARNESS_PROXY_PROVIDERS` | 需要走上述代理的 Harness 列表（逗号分隔，默认 `codex,agy,claude`；`dsh` 默认直连） |
| `TEXBANG_HARNESS_NO_PROXY` | 代理直连白名单（默认包含 `localhost`、回环与内网网段） |
| `TEXBANG_TRUSTED_PROXIES` | 逗号分隔的可信反向代理 IP/CIDR 列表（如 `127.0.0.1,::1,10.0.0.0/8`） |
| `TEXBANG_SMTP_HOST` / `TEXBANG_SMTP_PORT` | SMTP 服务器地址与端口（用于自动发送邀请邮件） |
| `TEXBANG_SMTP_USER` / `TEXBANG_SMTP_PASSWORD` | SMTP 登录账号与密码 |
| `TEXBANG_SMTP_FROM` | 发件人地址 |
| `TEXBANG_SMTP_TLS` / `TEXBANG_SMTP_SSL` | 是否启用 STARTTLS 或隐式 SSL |
| `TEXBANG_MCP_URL` / `TEXBANG_AGENT_TOKEN` | `texbang/mcp_bridge.py` stdio 桥接器连接的目标 MCP 地址与 `tb_agt_*` 令牌 |
