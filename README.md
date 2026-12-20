<div align="center">

<img src="docs/logo.svg" width="84" alt="TexBang">

# TexBang

**面向高校实验室与科研团队的自托管多人实时协作 LaTeX 写作平台**<br>
**原生集成沙箱化多 Harness 编程 Agent、双向隔离 SSH 同步与现代 2.5D 中文工作台**

集 Yjs CRDT 多人实时协同、四大主流 Coding Agent 隔离运行（CodeX / Agy / Claude Code / DSH）、<br>
本机 Git over SSH 与校园网服务器双向同步、西交及 CCF-A 顶会模板库与高速 BangTex 编译引擎于一体。

[![python](https://img.shields.io/github/actions/workflow/status/BangBangLab/TexBang/python.yml?branch=main&label=python)](https://github.com/BangBangLab/TexBang/actions/workflows/python.yml)
[![interface checks](https://img.shields.io/github/actions/workflow/status/BangBangLab/TexBang/checks.yml?branch=main&label=interface)](https://github.com/BangBangLab/TexBang/actions/workflows/checks.yml)
![runs on](https://img.shields.io/badge/runs%20on-Linux%20%C2%B7%20macOS%20%C2%B7%20Windows-007161)
[![license](https://img.shields.io/badge/license-MIT-d95d3a)](LICENSE)

**[核心定位](#texbang-解决什么问题)** ·
**[Agent 编程助手生态](#agent-编程助手生态)** ·
**[双向隔离 SSH 同步](#双向隔离-ssh-同步)** ·
**[2.5D 写作工作台](#现代-25d-写作与科研工作台)** ·
**[快速部署](#快速开始)** ·
**[完整文档](#延伸文档)**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/tour/hero-dark.webp">
  <img alt="TexBang 2.5D 工作台：在暖橙云白与黑曜余烬主题下编辑 LaTeX 摘要，右侧 PDF 实时重排，双击页面通过 SyncTeX 立即跳回对应源码行，右侧同步挂载沙箱化 CodeX 终端。" src="docs/tour/hero-light.webp" width="880">
</picture>

<sub>停笔即编译，双击 PDF 精准回跳源码行；左侧项目与批注、中央实时排版、右侧（或底部）沙箱化 Coding Agent 协同。</sub>

</div>

<table>
<tr>
<td align="center" width="25%"><img src="docs/tour/icon-machine.svg" width="38" alt=""><br><b>实验室自托管协作</b><br><sub>单进程 FastAPI + SQLite WAL + Yjs CRDT，支持邮箱邀请与部署期开放注册。</sub></td>
<td align="center" width="25%"><img src="docs/tour/icon-agent.svg" width="38" alt=""><br><b>沙箱编程 Agent 生态</b><br><sub>内置 Codex / agy / Claude Code 图形对话、终端与 DSH 原生 WebUI，并支持外部 MCP/REST。</sub></td>
<td align="center" width="25%"><img src="docs/tour/icon-ssh.svg" width="38" alt=""><br><b>双向隔离 SSH 同步</b><br><sub>笔记本 Git over SSH 推送与校园网服务器远端目录，内置三端 2.5D 图文教程。</sub></td>
<td align="center" width="25%"><img src="docs/tour/icon-shield.svg" width="38" alt=""><br><b>降权沙箱与零遥测</b><br><sub>Linux <code>bubblewrap</code> 强隔离、Fernet 密文存储凭据、纯 LaTeX 目录不锁死数据。</sub></td>
</tr>
</table>

---

## TexBang 解决什么问题

高校实验室与科研团队写论文时，往往面临四个割裂的痛点:

1. **云端协作平台数据外流且编译受限**：未发表论文、实验数据与源码不便上传公网 SaaS，免费版编译超时且无法自由安装宏包与私有学位模板。
2. **AI 编程助手与论文排版割裂**：CodeX、Agy、Claude Code、DSH 等强力 Coding Agent 擅长重构章节、写绘图脚本、查错改稿，但直接跑在共享服务器上存在越权读取他人项目与宿主机密钥的严重风险，且账号与费用难以按成员隔离。
3. **本地写作、GPU 算力机与网页协作难以打通**：个人笔记本通常没有校园网固定 IP，无法被服务器反向 SSH；而跑实验的 GPU 节点又需要将最新图表和结果无缝回流到多人合写的论文中。
4. **传统 LaTeX 编辑器上手门槛高**：缺少清晰的中文交互、护眼耐看的主题与代码语义配色、以及开箱即用的国内高校与顶会模板。

**TexBang 将这些问题收敛到一个可部署在实验室自有服务器上的单进程平台中**：网页端打开即写即编，内置四大隔离 Coding Agent 与项目上下文统一同步，同时通过隔离 Git over SSH 与外部 MCP/REST 将个人笔记本和远程 GPU 节点无缝接入同一份实时协同稿件。

---

## Agent 编程助手生态

在写作界面中可以直接与 Codex、Claude Code 和 agy 对话，使用 DSH 自带的 WebUI，或在项目沙箱内打开原生终端。外部助手也可通过 MCP 或 REST 接入。

### 1. 内置四大沙箱 Coding Harness 与灵活停靠布局

<table>
<tr>
<td width="54%"><img src="docs/tour/agent-harnesses.webp" alt="打开写作助手面板切换 CodeX、Agy、Claude Code、DSH 及账号/API Key 鉴权模式，在右侧沙箱 CodeX 终端中输入指令直接修改 main.tex 并触发实时编译，随后一键切换为类 VS Code 底部终端且会话不重启。" width="440"></td>
<td width="46%">

- **四大主流 Harness 原生探测**：按固定顺序支持 **CodeX**、**Agy**、**Claude Code**、**DSH**（以及**不使用助手**的纯手动模式）。TexBang 仅自动探测部署环境已安装的 CLI 二进制，不内置打包，易于随时升级。
- **统一图形对话**支持流式 Markdown、停止生成和查看工具输出及改动。点击输入框内的「＋」可附加文件、引用当前文件或源码选区。右边的两个菜单分别选择模型和推理强度，档位随模型变化。助手没有提供档位时会隐藏强度菜单。
- **连续工具调用**默认折叠成一行，例如「编辑了 5 个文件，执行了 10 条命令」。点击摘要可逐条查看命令、输出和文件差异。运行中或未完成的调用会在摘要中提示，历史会话也支持展开查看。
- **审批模式**默认是「自动」，助手请求执行工具时会自动获准，可能直接修改文件或运行命令。点击输入框左下方的「自动」可切到「询问」，逐次处理助手发来的权限请求。助手原本就允许的操作仍可直接执行。两种模式都会等你回答提问。
- **切换会话**。点击输入框下方的会话标题切换对话。标题旁的「＋」在当前窗口新建会话，保留草稿、附件和设置。旧对话可在「历史会话」中搜索、查看或继续。点击顶部助手名称右侧的「↗」可选择助手并打开独立窗口。每个项目最多同时打开 4 个助手窗口，含终端和 DSH。开满后仍可在当前窗口新建会话。
- **按成员配置凭据**。在助手设置中选择以下方式，保存后打开项目。
  - **Codex 和 Claude Code** 在多人部署中使用个人 API Key 或兼容的 Base URL 进入图形对话。订阅账号保留原生终端。单机模式的 Codex 也支持本地账号。
  - **agy** 使用个人账号。按登录提示打开授权链接，根据提示输入验证码。CLI 版本不兼容时可选择“改用终端”。
  - **DSH** 使用 API Key、Base URL 和模型设置，继续提供自己的 WebUI。
- **每个窗口单独运行**。刷新或短暂断线后可继续当前对话。在标题栏切换图形对话与终端时，助手会按原生会话 ID 继续同一对话。关闭窗口、空闲 24 小时、撤权或服务重启会结束进程，历史会话仍按用户和项目单独保存。只有具备项目编辑权限的本人可以访问。
- **项目沙箱**。两种审批模式沿用同一套项目隔离策略。Linux 上由 `bubblewrap` 限制项目和凭据的访问范围，服务以 root 运行时也会在沙箱内降权。
- **右侧 / 底部双布局，拖拽与切换零重启**：支持右侧栏或类 VS Code 底部面板停靠。拖动右栏左边缘可调至窗口宽度的 80%，窄屏浮层也可调宽，双击分隔线恢复默认宽度。调整面板宽高、切换停靠位置或打开上下文面板时，助手进程、连接和输入框都会保留。
- **无 X11 也能顺畅复制粘贴图文**：完整适配浏览器内剪贴板文本/图片粘贴（自动将图片落盘并插入转义路径，彻底规避无桌面环境下的 X11 剪贴板超时报错）与 OSC 52 终端文本复制。
- **按 Harness 细粒度代理分流**：支持通过 `TEXBANG_HARNESS_PROXY` 与 `TEXBANG_HARNESS_PROXY_PROVIDERS` 让指定 Harness（默认 `codex,agy,claude`）自动走实验室代理（如 Mihomo），其余工具直连校园内网。

</td>
</tr>
</table>

### 2. DSH 原生 WebUI 嵌入与跨 Harness 通用上下文同步

<table>
<tr>
<td width="46%">

- **DSH 原生 WebUI 同源嵌入**：针对 DSH 原生 TUI 交互不便的问题，TexBang 在沙箱内直接托管 DSH 原生 WebUI 并通过鉴权反向代理同源嵌入工作台（支持一键重启、一键独立标签页全屏打开，单实例支持最多 16 个项目并发运行态与 24 小时闲置回收）。
- **一次配置，全 Harness 通用生效**：在 Agent 面板顶部点击**上下文**图标，即可维护本项目的**项目记忆**、**模板与格式规范**、**写作风格**、**参考资料**与**可复用命令**。
- **自动打通 `AGENTS.md` / `CLAUDE.md` 与技能目录**：
  - 保存记忆或规范后自动创建并更新项目根目录的 `AGENTS.md`，同时维护 `CLAUDE.md` 自动引用 `@AGENTS.md`；
  - 可复用命令一键同步至 `.agents/skills/`（供 CodeX / Agy / DSH 读取）与 `.claude/commands/`（供 Claude Code 读取），避免为不同工具重复写提示词。

</td>
<td width="54%"><img src="docs/tour/agent-dsh-context.webp" alt="在上下文面板中保存项目记忆并一键同步命令，自动生成 AGENTS.md 与 CLAUDE.md 并同步技能目录；随后切换至 DSH 助手，工作台右侧直接嵌入原生的 DSH WebUI 交互界面。" width="440"></td>
</tr>
</table>

**在源码和预览中标记修改。** 在 LaTeX 编辑器选中文字后点「添加批注」或按 Ctrl+Alt+M，也可以在 PDF、HTML
预览中按住 H 拖动。两边都可以单击框选按钮标记一次，双击连续标记，再单击退出。
源码选区原样保留，注释等无法在预览中定位的内容也能交给 Agent。
原版面保留拖框形状，切换预览或重新编译时按 LaTeX 内容定位。文字和行内公式可以一起框选，
也可以单独选中公式。按 Ctrl+Z 可撤销整次框选。
在标记旁写下修改要求。点击评论框下的 **+** 可保存常用指令，点预设即可插入全文。
Codex 中用 `$revise`，Claude Code 中用 `/revise`，Agy 和 DSH 中调用
`revise` 技能。Agent 可以读取 LaTeX 位置并用绿色框标出改动。
新建 LaTeX 批注默认交给 `revise`。在批注的更多菜单里勾选「仅用于讨论」，
蓝色批注就只用于协作讨论。右键绿框可接收或追加要求。接收后可在「已解决」
查看对话历史或重新打开。详见[框选与修订](docs/texbang-guide.md#框选与修订)。

### 3. 外部 SSH / GPU 节点 Coding Agent 实时接入（MCP & REST）

<table>
<tr>
<td width="54%"><img src="docs/tour/agent-mcp.webp" alt="在协作者面板点击连接 SSH / 外部编程助手，签发带细粒度权限的项目级 tb_agt_ 令牌并获取 Streamable HTTP MCP JSON 与 stdio 桥接命令；远端 GPU 节点上的 Claude Code 调用接口后，编辑器左侧实时显示活跃助手状态，改动经 Yjs CRDT 即时同步并触发 PDF 重编。" width="440"></td>
<td width="46%">

- **项目级细粒度可吊销令牌**：在项目**协作者 / 共享**面板中点击**连接 SSH / 编程助手...**，即可为远端 GPU 服务器或个人电脑上的 Claude Code、CodeX、OpenCode 签发 `tb_agt_*` 令牌，精确限定权限范围（`read` / `write` / `compile` / `comment`）与有效期，随时一键吊销。
- **三种零门槛接入协议**：
  - **Streamable HTTP MCP（推荐）**：直接复制生成的 `.mcp.json`，连接 `/api/mcp/{project_id}`，提供文件读写、精准编辑、触发编译、诊断读取、批注回复与实时状态广播、框选读取与改动标记等 11 个 MCP 工具。
  - **零依赖 stdio Bridge**：将仅依赖 Python 3 标准库的 `texbang/mcp_bridge.py` 复制到任意远端服务器即可桥接仅支持 stdio 的 MCP 客户端。
  - **版本化 REST API**：通过 `/api/agent-api/v1/projects/{project_id}/files`、`/api/agent-api/v1/projects/{project_id}/edit`、`/api/agent-api/v1/projects/{project_id}/compile`、`/api/agent-api/v1/projects/{project_id}/presence` 将实验自动化脚本直接接入论文流水线。
- **实时 CRDT 合并与在线状态**：外部 Agent 的每次修改都直接进入服务端 Yjs CRDT 协同文档，与人类作者的光标无冲突合并、保留完整版本归属，并在侧栏展示**活跃的 SSH / 编程助手**实时状态。

</td>
</tr>
</table>

### Agent 模式一览

| 模式 | 适用场景 | 鉴权与计费 | 交互界面 |
| :--- | :--- | :--- | :--- |
| **CodeX** | 论文代码、公式重构、脚本排错 | 成员个人账号终端登录，或自定义 API Key / Base URL | 统一图形对话或原生终端（右侧 / 底部） |
| **Agy** | 多步骤论文润色与项目级任务 | 成员个人账号终端登录 | 统一图形对话或原生终端（右侧 / 底部） |
| **Claude Code** | 长上下文学术写作、审稿回复与结构调整 | 成员个人账号终端登录，或自定义 API Key / Base URL | 统一图形对话或原生终端（右侧 / 底部） |
| **DSH** | 高性价比日常写作与实验分析 | 成员个人自定义 API Key / Base URL | 沙箱内嵌 **DSH 原生 WebUI**（支持新标签页） |
| **外部 MCP / REST Agent** | 跑在实验室 GPU 服务器上的自动化实验与写稿闭环 | 项目级可吊销 `tb_agt_*` 令牌（最小权限） | 远端终端调用 MCP/REST，网页实时 CRDT 同步 |
| **不使用助手（手动）** | 专注纯手工撰写或禁用 AI 场景 | 无需配置任何凭据 | 隐藏助手面板，其余编辑/协作/SSH 功能全量可用 |

> [!NOTE]
> 是否以及如何在学术论文与出版物中使用 AI 辅助写作，完全由作者自行决定并遵循投稿会议/期刊的规范要求。

---

## 双向隔离 SSH 同步

实验室成员常常同时面临两种远程协作方向：**个人笔记本没有固定 IP，需要把本地写好的 LaTeX 推上 TexBang**；或者**校园网固定 IP 服务器上已有实验与论文目录，希望直接在 TexBang 中打开同步**。TexBang 在完全不暴露宿主机系统账号与 `~/.ssh` 的前提下同时打通了这两条链路。

<table>
<tr>
<td width="54%"><img src="docs/tour/ssh-workflow.webp" alt="打开我的 SSH 密钥与主机面板，在校园网服务器标签生成隔离 Ed25519 密钥，在本机 Git 推送标签添加笔记本公钥；随后打开内置 2.5D HTML 图文教程切换 Windows PowerShell / macOS / Linux 与两种 SSH 模式；最后进入项目并执行真实的 git push，本地提交瞬间同步进网页编辑器并自动重编 PDF。" width="440"></td>
<td width="46%">

### 模式一：本机 Git over SSH 推送（笔记本 -> TexBang）

- **无需校园网固定 IP，公网映射同样可用**：部署时开启 `TEXBANG_SSH_PORT=2222`（默认自动取浏览器访问域名/IP，也支持通过 `TEXBANG_SSH_PUBLIC_HOST` / `TEXBANG_SSH_PUBLIC_PORT` 指向公网映射端口），即可在宿舍、家中或公网直接向实验室 TexBang 推送论文。
- **开箱三步走**：在网页端**管理密钥与主机 -> 本机 Git 推送**登记笔记本 OpenSSH 公钥 -> 在 TexBang 网页端新建项目 -> 复制项目专属地址 `ssh://texbang@<host>:<port>/<project_id>.git` 执行 `git clone` / `git commit` / `git push` / `git pull`。
- **强隔离专用 SSH 服务端（`server/git_ssh_server.py`）**：严格禁用密码登录、交互式 Shell、PTY、端口转发与 SFTP，仅白名单放行 `git-upload-pack`（只读：`viewer` 及以上）与 `git-receive-pack`（写入：仅 `editor` / `owner`）。
- **与网页实时协作无缝融合**：接收 `git push` 前自动将网页端未提交改动快照留痕并拒绝非 fast-forward 强推覆盖；推送成功后自动折入实时 Yjs CRDT 文档、刷新编辑器内容、触发单次 LaTeX 编译并更新最近使用时间。
- 如果推送期间网页端又修改了受跟踪文件，或新建了与推送冲突的路径，服务器会拒绝推送并保留网页端内容。请先运行 `git pull`，合并后重新推送。推送会保留原始换行和脚本执行权限。

### 模式二：校园网服务器 SSH 文件夹双向同步（TexBang -> 服务器）

- **面向校园网固定 IP 服务器 / GPU 节点**：在项目页**其他方式 -> 打开 SSH 文件夹**中按引导生成每位成员专属的隔离 Ed25519 密钥对（权限 `0600`），添加主机别名与可选 `SHA256:...` 主机公钥指纹固定，防范中间人攻击。
- **彻底隔离宿主机 SSH 环境**：全部出站连接强制 `-F /dev/null`、`IdentitiesOnly=yes` 并剥离 `SSH_AUTH_SOCK`，绝不读取服务器系统 `~/.ssh`，不同成员的密钥与主机列表完全隔离。

### 内置三端 2.5D 图文教程

点击**图文教程**即可打开可视化 HTML/SVG 操作指引，支持 **Windows (PowerShell) / macOS / Linux** 一键切换与两种场景切换。教程自动嵌入当前主机、端口、项目 ID 与成员真实公钥，所有 `ssh-keygen`、`authorized_keys` 写入与 `git clone/push/pull` 命令均可一键复制直接粘贴运行。

</td>
</tr>
</table>

| 对比维度 | 本机 Git over SSH 推送 | 校园网服务器 SSH 文件夹 |
| :--- | :--- | :--- |
| **连接方向** | 你的笔记本主动连接 TexBang（`2222` 端口） | TexBang 服务端主动连接实验室固定 IP 服务器 |
| **网络要求** | 笔记本无需固定 IP，校园网内或公网端口映射均可 | 目标服务器需有校园网固定 IP 且开放 SSH |
| **典型用途** | 本地 VS Code / Neovim 离线写作、本地生成实验图后 `git push` 到团队稿件 | 直接挂载 GPU 算力机上的已有论文目录双向同步 |
| **认证与隔离** | 用户在站内登记本机公钥，仅放行 Git 协议且按项目角色鉴权 | 每用户独立隔离 Ed25519 私钥，支持 SHA-256 指纹固定 |

---

## 现代 2.5D 写作与科研工作台

<table>
<tr>
<td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/tour/hero-dark.webp"><img src="docs/tour/hero-light.webp" alt="实时编辑 LaTeX 摘要、PDF 自动增量编译与双击 SyncTeX 反向跳转" width="400"></picture></td>
<td width="50%">

### 停笔即编译，双向精准 SyncTeX

写作停顿约一秒即自动增量编译，仅重编当前改动章节，数十个文件的学位论文也能流畅跟手。内置 PDF 与 HTML 双视图实时跟随光标，在预览页任意位置双击即可精准回跳至对应源码行。

[编译机制说明 ->](docs/guide.md#the-page-follows-your-typing)

</td>
</tr>
<tr>
<td>

### 16 套 2.5D 撞色主题、代码配色策略与 BangTex（Beta）

- **16 套高辨识度 2.5D 扁平主题**：8 套纯白底浅色（默认**暖橙云白**）+ 4 套柔和暖纸浅色 + 4 套沉静中性石墨深色（默认**黑曜余烬**）。右上角主题画廊用纯 HTML 绘制每套主题的抽象工作台缩略图，所见即所得。
- **默认简体中文 + 即时双语切换**：覆盖项目主页、编辑器、设置、SSH 教程与管理员后台，右上角一键中/英切换。
- **专业 LaTeX 代码显示策略**：内置**经典苔藓**（柔和灰绿注释）、**学术暖墨**、**清冷矿石**、**鲜明高对比**、**柔和单色** 5 套经 WCAG 2.1 AA 对比度校验的策略；提供独立公式前景色、括号与 `\begin`/`\end` 配对高亮、缩进参考线、行号分隔线、当前行增强与自动拆行开关。
- **BangTex（Beta）高速引擎**：在设置中支持切换 `pdflatex`、`xelatex`、`lualatex` 及 TexBang 基于 XeTeX 重构的 **BangTex（Beta）** 引擎，显著提升大型中文论文编译速度。

</td>
<td><img src="docs/tour/themes-code.webp" alt="展开右上角 16 套 2.5D 主题画廊实时切换纯白浅色、暖纸与深色主题，演示中英双语切换，并在设置面板切换代码显示策略与 BangTex Beta 编译引擎。" width="400"></td>
</tr>
<tr>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="docs/tour/templates-dark.webp"><img src="docs/tour/templates-light.webp" alt="模板浏览器亮暗色展示：顶部分组为西交模板（默认西交课程报告模板）、会议论文（NeurIPS/ICML/ICLR/CVPR/ACL/AAAI/USENIX/ACM/IEEE/LNCS/IJCAI）与各大出版商模板。" width="400"></picture></td>
<td>

### 西交、CCF-A 顶会与出版商起始模板库

新建项目默认直接提供**西交课程报告模板**，模板浏览器按国内科研高频场景置顶分组：

- **西交模板**：西交课程报告模板、西交实验报告模板（部署实例还可通过本地私有模板目录扩展研究生学位论文等内部模板）。
- **会议论文**：内置 NeurIPS、ICML、ICLR、CVPR / ICCV、ACL / EMNLP / NAACL、AAAI、USENIX、ACM、IEEE Conference、LNCS、IJCAI 等主流会议模板。
- **出版商模板**：内置 IEEE Journal、Elsevier、Elsevier CAS、Springer Nature、AMS、REVTeX、Oxford、Wiley、Taylor & Francis、MDPI、PLOS，以及 Beamer 幻灯片、简历与信函模板。

</td>
</tr>
<tr>
<td>

### 多人实时协同编辑

点击项目**共享**或侧栏**协作者**，即可从实验室成员目录添加 `owner`、`editor` 或 `viewer`。基于服务端托管的 Yjs CRDT，实时展示协作者彩色命名光标、锚定批注与修改建议；`viewer` 在 WebSocket 同步层强制只读，不能向共享文档写入。

编辑权限被降为只读时，已打开的编辑器会立即锁定。当前页会为本次打开后编辑过的文件保留可能尚未同步的草稿。请在离开或刷新页面前复制或下载需要的内容。恢复编辑权限后，这些副本也不会自动提交。

[协作与权限模型 ->](#实验室多人协作与安全架构)

</td>
<td><img src="docs/tour/together.webp" alt="两位实验室协作者同时编辑同一段落，实时显示彩色命名光标并自动同步排版到右侧 PDF 页面。" width="400"></td>
</tr>
<tr>
<td><img src="docs/tour/errors.webp" alt="删除行内公式的闭合美元符号后，状态栏提示 1 个错误，编译抽屉用通俗中文解释原因与修复方式，撤销后错误立即消除。" width="400"></td>
<td>

### 通俗中文 LaTeX 报错诊断

将 `Missing $ inserted` 等晦涩底层日志直接转化为清晰的中文原因说明与优先修复指引，无需依赖 AI 即可快速定位排错。

[报错诊断详情 ->](docs/guide.md#it-tells-you-what-the-error-means)

</td>
</tr>
<tr>
<td>

### 官方元数据查验，零幻觉引用文献

在**文献**抽屉中直接检索 Crossref、OpenAlex、Semantic Scholar、arXiv 或按 ISBN 查询图书目录，核验官方记录后一键写入 `.bib` 文件并联动 `\cite{}` 自动补全，从源头杜绝模型编造不存在的参考文献。

[文献管理详情 ->](docs/guide.md#it-cannot-invent-a-citation)

</td>
<td><img src="docs/tour/citations.webp" alt="在文献抽屉中检索 Crossref 记录并一键添加到 references.bib，编辑器内输入 \cite{ 自动补全引用键，右侧 PDF 自动刷新引用编号与参考文献条目。" width="400"></td>
</tr>
<tr>
<td><img src="docs/tour/history-git.webp" alt="误删正文段落后在历史抽屉中一键恢复先前版本，随后在 Git 抽屉中展开补丁差异并完成提交。" width="400"></td>
<td>

### 每次停顿自动留痕，内置 Git 工作流

没有手动保存按钮，也不会丢稿。每次写作停顿都会记录带成员与 Agent 归属的版本快照，回收站永不自动清空；内置 Git 抽屉支持查看行级差异补丁、提交说明、推送与变更标注 PDF。

[历史与 Git 详情 ->](docs/guide.md#every-pause-is-a-version)

</td>
</tr>
<tr>
<td>

### 沙箱内运行 Python 绘图脚本

把生成论文图表的 Python 脚本直接放在项目目录中，像 `.tex` 一样在编辑器里修改配色或参数，按下 `Ctrl+Enter` 即可在 `bubblewrap` 沙箱中安全执行，新图表即时呈现在侧栏并自动更新到论文 PDF。

[数据绘图详情 ->](docs/guide.md#it-draws-a-figure-from-your-data)

</td>
<td><img src="docs/tour/script.webp" alt="打开项目内 Python 绘图脚本，将拟合曲线颜色改为 crimson 后按 Ctrl+Enter 在沙箱中运行，更新后的图表立刻显示在右侧并同步更新至论文 PDF 的 Figure 1。" width="400"></td>
</tr>
</table>

<details>
<summary><b>更多科研写作细节</b>：投稿检查清单、审稿回复、多格式导出、悬浮预览、离线拼写检查、Vim/Emacs 键位...</summary>
<br>

- **投稿前检查清单**：自动排查未定义引用、遗留 TODO、页数上限与双盲审稿信息泄露，并可按需核验引用是否已撤稿或预印本已正式发表。
- **多格式导出与投稿源码包**：同目录多文档各自独立生成 PDF；安装 `pandoc` 后支持导出带引用与插图的 Word（`.docx`）、HTML 与 Markdown；一键打包含 `.bbl` 的干净投稿源码压缩包（可选自动剔除注释）。
- **无需编译的悬浮预览**：鼠标悬停在公式、表格、插图路径或 `\ref` 上，直接在源码旁浮层呈现渲染结果。
- **批注与审稿回复**：支持源码行锚定批注、修改建议以及基于有文字且位置有效的未解决讨论批注生成审稿回复。
- **结构大纲与字数/页数上限监控**：在大纲中实时统计摘要或指定章节字数，在编辑栏底部对照目标页数上限。
- **离线拼写与语法检查**：服务端本地提供 5 种语言拼写检查与英文语法检查。
- **单目录多文档 & 论文 PDF 文件夹建库**：同一项目支持管理多个主文档；导入一组参考论文 PDF 可自动提取元数据生成校验后的 `.bib`。
- **高效交互细节**：项目列表仅在真实编辑或编译后更新最近使用时间；编辑器左上角提供合并式 2.5D Logo + 返回主页小房子按钮；支持 Vim / Emacs 键位与暗色外壳下的白底文档模式。

[阅读完整功能手册 ->](docs/guide.md)

</details>

---

## 实验室多人协作与安全架构

TexBang 面向实验室服务器长期稳定运行设计，默认遵循**最小权限、凭据分离、执行沙箱化**原则：

1. **两种成员准入策略**：
   - **邀请制（默认）**：管理员在**管理 -> 邀请**或执行 `./texbang-cli invite` 生成绑定邮箱的一次性注册链接（可选 SMTP 自动发信）。
   - **部署期开放自助注册（可选，运行期锁定不可修改）**：启动时配置 `TEXBANG_ALLOW_SELF_REGISTER=1` 或 `--allow-self-register`（需配合 SMTP），未登录用户可在登录页点击**注册新账号**通过邮箱验证链接自行注册普通成员（`member`）账号；策略在启动时固化，防止运行期被意外篡改。
2. **集中式默认拒绝 ACL**：每个项目按 `owner` / `editor` / `viewer` 分级授权，所有用户（包括实验室管理员）仅能看到并访问显式加入的项目；外部 Coding Agent 令牌受限于 `read` / `write` / `compile` / `comment` 细粒度 Scope，成员降为只读会立即停止写入。移除成员或停用账号会断开相应连接。

| 安全与运维维度 | TexBang 实现机制 |
| :--- | :--- |
| **实时多人协同** | 服务端托管 Yjs CRDT（`pycrdt`），单进程 `SyncHub` 无冲突合并，`viewer` 写入在 WebSocket 层被拒绝，编辑器收到只读提示。 |
| **编译与 Agent 沙箱** | Linux `bubblewrap`（`bwrap`）白名单挂载；TeX/脚本/HTML 开启 `--unshare-net`；`root` 部署运行 Harness 强制 `--unshare-user --uid 1000 --gid 1000 --cap-drop ALL` 降权且 Fail-Closed。 |
| **静态凭据加密** | SMTP 密码与全部成员 API Key 经 `texbang/crypto.py`（Fernet `SecretBox`）加密存储，主密钥保存于独立 `0600` `.secret.key` 或 `TEXBANG_SECRET_KEY`，与 SQLite 快照分离。 |
| **双向 SSH 隔离** | 内置 Git over SSH 仅放行 Git 协议；出站 SSH 强制 `-F /dev/null`、`IdentitiesOnly=yes` 与每用户独立 `0600` 密钥目录，支持 SHA-256 指纹固定。 |
| **审计与在线备份** | 全链路操作审计日志（`auth.` / `admin.` / `project.` / `ssh.` / `agent.`）与零停机 SQLite WAL 在线快照备份（Web 后台或 `./texbang-cli backup`）。 |

完整实验室运维、Nginx HTTPS 反向代理、公网 SSH 端口映射与备份教程请参阅 [TexBang 实验室平台指南](docs/texbang-guide.md)。

---

## 快速开始

推荐在 Linux 服务器（Ubuntu 22.04+ / Debian 12+）部署，环境需要 **Python 3.10+**、**Node.js 20+**、**TeX Live**、**git**，以及 Linux 下的 **bubblewrap**（`bwrap`）。

```bash
# 1. 克隆仓库并安装 Python 与前端构建产物
git clone https://github.com/BangBangLab/TexBang.git
cd TexBang
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cd frontend
npm ci
npm run build
cd ..

# 2. 初始化首位实验室管理员（也可跳过，首次启动时访问日志打印的一次性 /bootstrap 链接）
./texbang-cli init-admin --email admin@lab.edu --name "Lab Admin"

# 3. 启动单进程服务（按需开启 2222 端口隔离 Git over SSH 与自助注册）
.venv/bin/python -u server/run.py \
  --host 127.0.0.1 \
  --port 8450 \
  --ssh-port 2222
```

1. 浏览器访问 `http://127.0.0.1:8450` 登录管理员账号（生产环境建议配合 `deploy/nginx/tex.conf.example` 配置 HTTPS 反向代理）。
2. 在**管理 -> 邀请**生成成员注册链接，或通过 `TEXBANG_ALLOW_SELF_REGISTER=1`（配合 SMTP）在部署启动时开放非管理员邮箱自助注册。
3. 若需启用站内沙箱 Coding Agent，在部署账号下安装对应 CLI（`codex`、`agy`、`claude`、`dsh`）即可被自动探测；如需代理分流，配置 `TEXBANG_HARNESS_PROXY` 与 `TEXBANG_HARNESS_PROXY_PROVIDERS`。

> [!IMPORTANT]
> 请始终以**单进程单 Worker** 模式运行 TexBang。项目内存会话与 Yjs CRDT 协同中心（`SyncHub`）驻留在同一事件循环中，多 Worker 会破坏实时协同状态。

<details>
<summary><b>常用环境变量与可选增强工具</b></summary>
<br>

**核心环境变量**（完整列表见 [docs/texbang-guide.md](docs/texbang-guide.md#8-环境变量参考)）：

- `TEXBANG_SSH_PORT` / `TEXBANG_SSH_HOST`：开启内置隔离 Git over SSH 服务（如 `2222` / `0.0.0.0`）。
- `TEXBANG_SSH_PUBLIC_HOST` / `TEXBANG_SSH_PUBLIC_PORT`：覆盖展示给用户的公网映射域名与端口（留空则自动取浏览器访问域名/IP）。
- `TEXBANG_ALLOW_SELF_REGISTER`：设为 `1` 在部署期开启非管理员邮箱自助注册（需配置 SMTP，启动后锁定）。
- `TEXBANG_SANDBOX_MODE`：`bubblewrap` 沙箱模式（`auto` / `strict` / `off`；`root` 下运行 Harness 强制 Fail-Closed）。
- `TEXBANG_HARNESS_PROXY` / `TEXBANG_HARNESS_PROXY_PROVIDERS` / `TEXBANG_HARNESS_NO_PROXY`：Coding Harness 代理分流与内网直连白名单。
- `TEXBANG_STATE_DIR` / `TEXBANG_SECRET_KEY` / `TEXBANG_TRUSTED_PROXIES` / `NEXTTEX_MAX_BUILDS`：状态目录、加密主密钥、反代信任网段与并发编译上限。

**可选工具**：

- `codex`、`agy`、`claude`、`dsh`：启用对应的站内沙箱 Coding Agent（含 DSH 原生 WebUI）。
- `bangtex`：启用高速 **BangTex（Beta）** 编译引擎（见 `scripts/install-bangtex.sh`）。
- `pandoc`：支持导出 Word（`.docx`）、HTML 与 Markdown。
- `poppler-utils`（`pdftotext`、`pdftocairo`）：支持 PDF 框选定位、从论文 PDF 文件夹批量提取文献与渲染局部预览。
- `chktex` 与 `latexdiff`：提供 LaTeX 语法风格检查与可视化变更标注 PDF。
- `openssh-client`（`ssh`、`ssh-keygen`、`ssh-keyscan`）：用于连接校园网固定 IP 服务器的远端 SSH 目录。

</details>

---

## 常用快捷键

| macOS | Windows / Linux | 功能 |
| :--- | :--- | :--- |
| <kbd>⌘</kbd> <kbd>K</kbd> | <kbd>Ctrl</kbd> <kbd>K</kbd> | 命令面板：快速搜索操作、设置或文件 |
| <kbd>⌘</kbd> <kbd>↵</kbd> | <kbd>Ctrl</kbd> <kbd>↵</kbd> | 正向 SyncTeX：定位当前源码行对应的 PDF 位置 / 运行绘图脚本 |
| 双击 PDF 页面 | 双击 PDF 页面 | 反向 SyncTeX：跳回生成该处排版的源码行 |
| <kbd>F8</kbd> | <kbd>F8</kbd> | 跳转到下一个编译错误 |
| <kbd>⌘</kbd> <kbd>B</kbd> | <kbd>Ctrl</kbd> <kbd>B</kbd> | 展开或收起左侧抽屉 |
| <kbd>⌘</kbd> <kbd>⌥</kbd> <kbd>A</kbd> | <kbd>Ctrl</kbd> <kbd>Alt</kbd> <kbd>A</kbd> | 展开或收起 Coding Agent 面板 |
| <kbd>⌘</kbd> <kbd>⇧</kbd> <kbd>F</kbd> | <kbd>Ctrl</kbd> <kbd>Shift</kbd> <kbd>F</kbd> | 跨文件全局搜索与替换 |
| <kbd>⌘</kbd> <kbd>⌥</kbd> <kbd>R</kbd> | <kbd>Ctrl</kbd> <kbd>Alt</kbd> <kbd>R</kbd> | 专注阅读模式（全屏浏览预览页面） |

[查看完整快捷键列表 ->](docs/keyboard.md)

---

## What leaves this machine（外联网络与隐私边界）

TexBang **没有任何遥测或埋点代码**。所有对外网络请求都仅在你明确触发对应功能时发出:

| 触发功能 | 外联目标 | 触发时机 |
| :--- | :--- | :--- |
| 内置 Coding Harness 对话 | Anthropic、OpenAI、Google、DeepSeek 或配置的服务地址 | 登录、启动助手、获取模型列表、发送消息或执行工具时 |
| 文献检索与 DOI 核验 | Crossref、OpenAlex、Semantic Scholar、arXiv、doi.org | 仅当你在文献抽屉检索或核验引用时 |
| 图书 ISBN 检索 | Open Library、Google Books | 仅当你按 ISBN 检索或核验图书条目时 |
| 绘图脚本安装依赖 | pypi.org | 仅当你明确点击安装缺失 Python 包时 |
| 欧洲语言离线词表 | cdn.jsdelivr.net | 仅首次启用德/法/西/葡语拼写检查时下载并校验 SHA-256 |
| 外部项目导入 | arxiv.org 或你填写的 Git 仓库地址 | 仅当你主动执行「从外部导入」时 |
| 邀请发信与 SSH 同步 | 实验室配置的 SMTP 服务器或用户配置的校园网 SSH 服务器 | 仅在管理员或用户显式配置后触发 |

<details>
<summary><b>完整外联主机清单与自动化守卫说明</b></summary>
<br>

1. **Coding Agent 与自定义端点**：仅连接 Anthropic、OpenAI 或用户/实验室自行配置的 API Base URL（以及可选的 `TEXBANG_HARNESS_PROXY`）。若打开已发布的静态解释页面，其沙箱仅允许加载 `fonts.googleapis.com` 与 `fonts.gstatic.com` 字体。
2. **文献与图书元数据**：Crossref（`api.crossref.org`）、OpenAlex（`api.openalex.org`）、Semantic Scholar（`api.semanticscholar.org`）、arXiv（`export.arxiv.org`）、`doi.org` / `dx.doi.org`、Open Library（`openlibrary.org`）与 Google Books（`www.googleapis.com`）。除非在设置中填写了礼貌联系邮箱，否则不附带任何联系信息。
3. **按需下载**：`pypi.org`（仅点击安装绘图脚本依赖时）、`cdn.jsdelivr.net`（仅首次拉取带 SHA-256 校验的德/法/西/葡语词表时）、`arxiv.org`（导入 arXiv 源码时）。
4. **实验室自有设施**：管理员配置的 SMTP 发信服务与成员配置的校园网 SSH 主机。

`tests/test_cross_platform.py` 会自动扫描全部后端 Python 源码，如果出现未在此处登记的新外联域名，测试将直接失败。

</details>

---

## 延伸文档

| 文档 | 内容说明 |
| :--- | :--- |
| [实验室平台运维指南](docs/texbang-guide.md) | 管理员初始化、邀请与开放注册、双向隔离 SSH、MCP/REST 接入、沙箱与备份完整指南。 |
| [完整功能手册](docs/guide.md) | 增量编译、文献检索、审稿回复、绘图脚本与协作机制深度说明。 |
| [首次上手教程](docs/first-session.md) | 20 分钟完整演练编辑、排错与实时预览工作流。 |
| [全部快捷键参考](docs/keyboard.md) | 编辑器、预览页、文件树与助手面板全量快捷键。 |
| [系统架构说明](docs/architecture.md) | 分层模块结构、路由组织与工程依赖规范。 |
| [测试与验证体系](docs/testing.md) | 单元测试、API、Vitest、Playwright E2E 与性能基准说明。 |

> 在项目主页点击**反馈问题**（或在编辑器左下角点击**反馈问题**），TexBang 会自动生成已脱敏的诊断信息供提交 Issue 使用（详见 [docs/bug-reports.md](docs/bug-reports.md)）。

## 许可证

MIT. 详见 [LICENSE](LICENSE)。

TexBang 基于开源项目 NextTex 与 OmniTex 演进构建，面向高校实验室与科研团队提供自托管多人协作、沙箱化多 Harness Coding Agent 与双向隔离 SSH 论文写作平台。
