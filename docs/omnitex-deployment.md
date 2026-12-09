# OmniTex 本机部署

在仓库根目录启动服务，即可用浏览器编辑 TeX 论文，切换 PDF 和带 MathML 的 HTML 预览，也可以将两种格式单独打开或下载。服务及其数据位于本目录，默认只监听本机 `127.0.0.1:8450`。

## 启动与登录

以下命令在已配置好 Python、TeX 和 HTML 转换器的部署目录中运行。

```sh
./omnitex start
./omnitex url
```

在浏览器打开第二条命令打印的私人登录链接。首次进入时可按界面提示设置密码。运行 `./omnitex status` 查看进程，`./omnitex stop` 停止，`./omnitex restart` 重启。日志位于 `.omnitex/logs/server.log`。服务通过本目录的启动脚本管理，机器重启后可再次运行 `./omnitex start`。

## 可选的 Nginx 网关

本机浏览器可以直接使用上面的登录链接。需要通过自己的域名访问时，可在已有的 Linux Nginx 和 systemd 环境中配置反向代理。仓库提供由 Nginx 直接终止 TLS 的示例，保留了编辑器的 WebSocket 和事件流。使用已有的前置代理时，请沿用该网关的 TLS 配置和可信代理设置。

将 `deploy/nginx/tex.conf.example` 复制为自己的 `.conf` 文件，例如 `.omnitex/gateway/paper.conf`。编辑域名、证书和私钥路径以及后端地址。私有配置可存于被 Git 忽略的 `.omnitex/` 或 `deploy/nginx/*.conf`。证书和私钥沿用系统的证书管理方式。

以下 Bash 示例假定 Nginx 已加载 `sites-enabled` 中的站点。把示例域名改为已配置 DNS 和证书的域名，按实际安装设置两个目录。可以重复传入 `--host`。

```bash
site=(
  --config "$PWD/.omnitex/gateway/paper.conf"
  --gateway-dir /etc/nginx/sites-available
  --enabled-dir /etc/nginx/sites-enabled
  --origin http://127.0.0.1:8450
  --host paper.example.invalid
)
./deploy/enable-tex --check "${site[@]}"
```

`--check` 在本地核对参数、目录和同名配置。确认要启用站点后运行 `./deploy/enable-tex --apply "${site[@]}"`。它会先检查后端登录页，安装站点配置，创建启用链接，执行 `sudo nginx -t` 并重载系统 Nginx，最后逐个检查 HTTP 跳转、HTTPS 登录页和 API 鉴权。默认从 HTTP 80 和 HTTPS 443 检查域名，自定义公开端口时同时设置 `--http-port`、`--https-port` 和配置中的跳转地址。已有的不同配置或链接需要由网关管理员处理。

## 编辑和导出

- **新建托管项目**。在项目列表中选择 **New project**，填写名称，留空 **Folder**。项目文件保存在本目录的 `projects/<项目名>/`。
- **打开服务器本地论文**。在 **Other ways in** 选择 **Open a folder**，浏览或输入服务器上的项目目录。编辑会写回原始文件。对于本部署目录以外的项目，编译产物和编辑器状态放在 `.omnitex/external-projects/<项目编号>/`。
- **预览或单独打开**。打开项目后，在右侧选择有 `\documentclass` 的主文件，再点 **PDF** 或 **HTML**。旁边的 **↗** 在新标签页打开当前格式和主文件。编辑器里改选其他主文件后，独立页继续显示原选文档。启用自动编译后，预览会跟随已保存的改动更新。独立页面按 **Ctrl+B** 可重新编译当前文档。HTML 阅读页的外观选项为 **Default**（跟随界面）、**Light**（浅色）和 **Dark**（深色）。
- **下载 PDF**。从侧栏 **Download** 下载所选主文件的 PDF。自动模式为常见的 CTeX 类和 xeCJK 选择 XeLaTeX。项目的 **Engine** 设置或主文件首行的 `% !TeX program = xelatex` 可以指定引擎。
- **下载 HTML**。在侧栏 **Download** 找到对应主文件，点击 **Build HTML**。**Open HTML** 打开这次构建的网页，**HTML ZIP** 下载同一版本。解压到同一目录后打开 `index.html`，图片、样式、字体和公式可离线浏览。

## 打开 SSH 上的论文

1. 在运行 OmniTex 的系统账号下，将远端配置为 `~/.ssh/config` 中具名的 `Host`，也可以通过 `Include` 引入。确保该账号已核验主机密钥，并能凭现有密钥或 SSH agent 进行非交互式 SFTP 连接。
2. 在项目列表打开 **Other ways in → Open an SSH folder**，选择主机，点击 **Connect**。进入子目录或输入路径后按回车，确认显示的是论文目录，再点 **Open this folder**。之后可从项目列表按主机别名或远端路径搜索并重新打开。
3. 正常编辑和编译。OmniTex 先把改动存入本机工作副本，并通过 SFTP 与远端目录双向同步。窗口底部显示主机和目录，**Synced to remote** 表示已同步。遇到 **SSH offline** 可以继续编辑，待传数量会显示在底部。恢复连接后会自动重试，也可以点击状态栏后选择 **Reconnect**。覆盖或删除前会先保留远端原文件，覆盖期间原路径可能短暂不可见，中断的同步会在重连后恢复。
4. 如果两端改了同一文件，点击底部的冲突提示。可以先下载两侧的文件，再选 **Use local version** 或 **Use remote version**。某一侧已删除时会显示相应的删除选项。处理后面板会给出本机保留副本的路径。

## 组件和文件

| 位置 | 用途 |
| --- | --- |
| `nexttex/`、`server/`、`frontend/` | 仓库沿用 NextTex v4.54.5 的源码目录。OmniTex 的编辑器、项目管理和 HTML 导出修改直接维护在这些目录中。[上游版本](https://github.com/dakshitha-a/NextTex/tree/e9763c74cd1bc0762ccee240e5d307ffbaf0d96b) |
| `3rdparty/ar5ivist/` | 固定到指定提交的 ar5ivist 上游子模块，提供构建配方。部署直接运行配方指定的 latexml-oxide 0.8.0 和 ar5iv 参数。[ar5ivist](https://github.com/dginev/ar5ivist/tree/44d853ab2d094c2ea66632b5db47aa3c8adf2e61) · [转换器版本](https://github.com/dginev/latexml-oxide/releases/tag/v0.8.0) |
| `deploy/ar5iv-profile.json`、`deploy/fonts.sha256` | HTML 转换参数和离线字体资源指纹。它们与绑定、文档路径和源文件共同决定 HTML 的缓存版本。 |
| `.omnitex/runtime/` | Python 环境、HTML 转换器和本地 TeX Live 2026。PDF 由 latexmk 编排，已安装 XeLaTeX、CTeX、Fandol、BibTeX、Biber 和 SyncTeX。[TinyTeX 发行包](https://github.com/rstudio/tinytex-releases/releases/tag/v2026.11) |
| `.omnitex/state/nexttex/` | 登录信息和项目登记表。 |
| `.omnitex/ssh-projects/<目录编号>/` | SSH 项目的本机工作副本 `source/`、同步状态及冲突归档 `conflicts/`。PDF 和 HTML 在 OmniTex 所在机器编译。 |
| `.omnitex/web-builds/` | 按项目和源码版本保存的可浏览网页和 ZIP。 |
| `examples/minimal-article/` | 随源码提供的可选示例，可用 **Open a folder** 打开。自己的论文和中英文测试稿可另行放入 `projects/`。 |

PDF 使用原始文档类。HTML 使用 ar5iv 的网页排版，`ar5iv-bindings/` 将常用 CTeX 类和中文标签转换为网页结构，`offline-fonts/` 提供本地字体。按纸张布局的选项及期刊自定义宏需要按项目核对转换结果，转换器给出的告警会显示在导出按钮旁。

## 源码与验证

克隆时加上 `--recurse-submodules` 可取得固定版本的 ar5ivist 配方。已有工作树可在根目录运行 `git submodule update --init --recursive`。新克隆包含字体、许可证、转换参数和绑定。首次运行还需准备上表所列的本地工具链，并在 `frontend/` 下运行 `npm ci` 和 `npm run build` 生成 `frontend/dist/`。已部署实例的项目、状态与历史构建保存在原有的 `projects/` 和 `.omnitex/`。

更新离线字体时需同步更新 `deploy/fonts.sha256`。按文件名排序遍历 `offline-fonts/`，依次向 SHA-256 写入 UTF-8 文件名、一个零字节和文件内容的 SHA-256 二进制摘要。将最终十六进制摘要写入校验文件，末尾保留换行。安装开发依赖后，可在仓库根目录运行 `python -m pytest tests/test_omnitex_layout.py` 核对。编辑器的开发环境和上游使用指引见 [NextTex 说明](../README.md)。
