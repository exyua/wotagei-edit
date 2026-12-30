# 完整版安装与联动 · Windows

如果只想把成片拖进 PR，装好[基础版](INSTALL.md)就够了。下面这套配置适合想直接对助手说“把这三段按顺序排进时间线”或“用 AE 把刚才的合成渲染出来”的人。

仓库随附的 [adobe-local.cjs](adobe-local.cjs) 是本项目的本地桥接脚本，使用标准输入输出（stdio）与助手通信。它由 MCP 客户端启动，不开网络端口。它会在自己的目录里写 JSX、工程和渲染文件，并能启动本机 Adobe 软件。只在可信工作区使用，先拿素材副本试跑。模型是否将提示或工具结果发送到云端取决于你的客户端设置。

## 1. 准备软件和素材

- 装好[基础版](INSTALL.md)的 Python 和 FFmpeg。Adobe 桥接脚本本身只用 Node.js 内置模块，无需 npm install。
- 从 [Node.js 官网](https://nodejs.org/) 安装 LTS 版，建议 22 或更高。打开新的 PowerShell。
- 只用 PR 就装 Premiere Pro，只用 AE 就装 After Effects。先手动启动一次，完成登录并处理首次启动提示。默认路径按 Windows 版 2026 编写，其他版本请改路径并先做短片测试。
- 准备两段本地短视频。建议先用相同分辨率、相同帧率的 H.264 MP4。桥接脚本接受 MP4、MOV、MXF、AVI 和 M4V 的本地盘符绝对路径，能否解码还取决于 Adobe 软件。音频、LRC 和字体交给基础版处理。

## 2. 安放桥接脚本

在解压后的仓库根目录打开 PowerShell。示例用 D 盘，没装 D 盘就换成自己的可写目录，后面的路径也要一起改。桥接目录请与仓库分开，以免把生成的工程提交到 GitHub。

```powershell
$bridge = 'D:/Wota/AdobeBridge'
New-Item -ItemType Directory -Force -Path $bridge | Out-Null
$server = Join-Path $bridge 'adobe-local.cjs'
if (Test-Path $server) { throw '已有同名文件，请先备份或换用空目录' }
Copy-Item -LiteralPath './adobe-local.cjs' -Destination $server
Copy-Item -LiteralPath './uxp' -Destination $bridge -Recurse
node (Join-Path $bridge 'uxp/install.cjs')
(Get-Command node).Source
node --version
node --check $server
```

记下 node.exe 的路径。最后一条命令正常时没有输出。先在 PowerShell 里检查服务，不会启动 PR 或 AE。

```powershell
'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"adobe_status","arguments":{}}}' | node $server
```

返回内容里的 prFound、aeFound 表示程序文件是否存在。pr、ae 表示进程是否正在运行。比如 prFound 为 true、pr 为 false，表示路径正确且 PR 目前没开。root 是输出目录，projects 列出里面的 PR 和 AE 工程。首次使用时列表可以为空。

## 3. 连接助手

### Codex

在用户目录的 `.codex/config.toml` 中添加以下配置。若设置了 CODEX_HOME，请编辑该目录里的 config.toml。先备份配置，保留其他服务。已有同名服务时只改对应段落，不能重复添加。把 command 改为上一步查到的 node.exe 路径。Windows 路径可使用正斜杠。[Codex MCP 配置说明](https://developers.openai.com/codex/mcp/)

```toml
[mcp_servers.adobe_local]
command = "C:/Program Files/nodejs/node.exe"
args = ["D:/Wota/AdobeBridge/adobe-local.cjs"]

[mcp_servers.adobe_local.env]
WOTA_PR = "C:/Program Files/Adobe/Adobe Premiere Pro 2026/Adobe Premiere Pro.exe"
WOTA_AE = "C:/Program Files/Adobe/Adobe After Effects 2026/Support Files/AfterFX.exe"
```

如果软件装在其他位置，找到实际的 Adobe Premiere Pro.exe 和 AfterFX.exe，再替换对应值。环境变量只在客户端启动服务时生效。要在同一个 PowerShell 窗口先验证自定义位置，可以先设置 `$env:WOTA_PR` 和 `$env:WOTA_AE`，再运行上面的状态检查。

### DeepSeek Harness 或其他支持 stdio 的客户端

在客户端支持的本地 MCP 配置入口添加服务，名称填 adobe_local，传输类型选 stdio。程序、参数和环境变量与上面相同。如果客户端接受 mcpServers 格式，可参考下面的 JSON。不同客户端配置位置和外层字段可能不同，先核对现有格式，不要覆盖其他服务。

```json
{
  "mcpServers": {
    "adobe_local": {
      "command": "C:/Program Files/nodejs/node.exe",
      "args": ["D:/Wota/AdobeBridge/adobe-local.cjs"],
      "env": {
        "WOTA_PR": "C:/Program Files/Adobe/Adobe Premiere Pro 2026/Adobe Premiere Pro.exe",
        "WOTA_AE": "C:/Program Files/Adobe/Adobe After Effects 2026/Support Files/AfterFX.exe"
      }
    }
  }
}
```

重新加载服务或重启客户端，新建会话，让助手执行下面这句话。

> 列出 adobe_local 提供的工具，实际调用 adobe_status，告诉我程序路径是否有效、哪些软件正在运行、工程保存在哪。先不要启动 Adobe 软件。

应能看到 adobe_status、adobe_assemble、pr_open_project、pr_preview_status 和 ae_render。若只能看到前三项中的一部分，请检查实际加载的脚本路径及客户端的工具开关。只复制 SKILL.md 不会注册 MCP。

## 4. 在 Premiere Pro 里预览

安装脚本将插件放入当前用户的 %APPDATA%/Adobe/UXP/Plugins/External/com.wotagei.preview。不要分享本机生成的 pair.js。保存手中工作后正常重启 PR，再重连 MCP。Windows 上的 Premiere 26.0.2 已测试自动加载，用 pr_connect 确认。

### Wotagei Preview 1.2.0

升级时先备份已有桥接代码，只更新桥接目录中的 uxp 源码并运行该目录下的 node uxp/install.cjs。保留原配对文件和项目登记。正常重启 Premiere 并刷新 MCP 工具列表后，检查 pr_connect 返回 editVersion=3。仅等长替换需要 ffprobe.exe。优先读取 WOTA_FFPROBE 指定的绝对路径，其次查找桥接脚本同目录，最后查找 PATH。请使用可信的可执行文件。见[新接口与实机检查](references/live-edit.md)。

离线验证在仓库根目录运行 node uxp/test.cjs、node uxp/edit.test.cjs 和 python scripts/test_stage_layers.py。桥接测试在 Windows 上运行。

### PR 已运行时优先走 UXP

同一作品复用当前工作工程，先核对路径和序列。新增的查询、删除、另存和关闭接口见[受管工程操作](references/desktop-adobe.md#受管工程操作)。

1. pr_connect 成功后优先复用已确认的工作工程，仅首次无工程或用户指定时新建。每个写入都给独立 requestId（8 至 80 位英文字母、数字、下划线或短横线）。相同请求沿用原 ID。超时先 pr_inspect 查现状，禁止换 ID 盲重试。
2. 分轨预览用 pr_import_xml，xml 填可信的本地 FCP 7 XML 绝对路径。核对 added 返回的序列名。另一路可用 pr_import_media 导入 files，pr_create_sequence 按唯一根目录素材 media 建序列。不要再导入 XML 已带入的同一路径。
3. pr_insert_clip 会波纹插入。pr_set_motion 和 pr_set_audio 需核对片段名 clip、零起算的 track 和 index。level 是原生数值，不能直接填 dB。关键帧 at 用素材秒数。
4. pr_open_sequence 指定 sequence 和可选秒数 seconds，再用 pr_inspect 传 project 和 sequence 核对规格、轨道、时长、离线状态及单独音乐轨，最后 pr_save_project。回读不等于试听。打开工程或序列可能改变活动窗口。
5. 工具缺失先重连 adobe_local 或开新会话。插件离线检查安装与 PR 状态。以下传统流程仅供未连接时使用，涉及前台操作先遵守接管保护。



如果 PR 里正开着别的工程，请先看[如何隔离工程并验证 AE 和 PR 的画面](references/desktop-adobe.md)。需要助手点击界面时，客户端还得支持桌面操作，并取得你的授权。

**从视频新建工程。** 先保存自己的工作并手动退出 PR。用 adobe_status 确认 pr 为 false。向助手发送下面的要求，把路径换成自己的。只预览一条成片时，列表里放这一个文件就行。

> 调用 adobe_assemble，host 选 pr，files 依次填 D:/Wota/intro.mp4 和 D:/Wota/main.mp4。记下 expected，等 adobe_status 的 projects 里出现同名且大小非零的 .prproj。打开后核对 Assembly 序列的顺序、画面和声音。不要改我的原工程。

**PR 已开，手上已有预览工程。** 不需要退出。让助手调用 pr_open_project，参数 project 填现有 .prproj 的绝对路径，例如 D:/Wota/preview.prproj。再用 pr_preview_status 传同一路径复查。active 为 true 只表示活动窗口标题与工程路径相符，仍需查看时间线是否有媒体离线。它不会把新序列插进当前工程。

新建工程使用 Premiere 的脚本启动方式，版本差异可能导致 PR 启动了却没有生成工程。先看有没有欢迎页或弹窗，再看 expected 文件是否出现。若当前版本不执行脚本，可在 PR 里另建工程，导入视频，按顺序拖入新序列。不要强制结束正在运行的 PR。

## 5. 在 After Effects 里建合成、渲染

先准备两段短片。桥接脚本请求单独的无界面实例，遇到已有内容的工程会退出处理。第一次试跑建议保存原工程并手动退出 AE。

1. 让助手调用 adobe_assemble，参数用下方示例。第一段决定合成的尺寸、像素宽高比和帧率，各段按顺序首尾相接。
2. 记录返回的 expected。等 adobe_status 列出对应的非空 .aep。用 AE 打开可查看名为 Assembly 的合成。需要直接渲染时，保留这个合成名。
3. 调用 ae_render 时，project 只填刚生成的 AEP 文件名，含 .aep 后缀。不要传目录、完整路径或自行改过的名字。它只接受桥接目录内符合生成命名规则的 AEP。
4. 按本次返回的 expected 查找 MP4。等文件大小稳定后，用 FFmpeg 完整解码检查，再带声回放。launched 和 expected 只说明已请求启动及预期输出，不能证明渲染成功。

```json
{"host":"ae","files":["D:/Wota/intro.mp4","D:/Wota/main.mp4"]}
```

也可以把下面这句话发给助手。

> 用刚才返回的 AEP 文件名调用 ae_render。等新 MP4 写完，用 FFmpeg 检查能否完整解码，告诉我实际路径、时长和有无音轨。没生成时保留日志，不要重复启动。

AE 启动后没输出时，检查脚本权限、素材编码、渲染日志和版本兼容性。只有明确提示写文件权限不足时，才考虑在 AE 的“脚本和表达式”设置中检查“允许脚本写入文件和访问网络”。这个选项同时涉及网络权限，先确认脚本来源。[Adobe 脚本说明](https://helpx.adobe.com/after-effects/using/scripts.html)

## 分层处理

要看最终效果，只把基础版的 final.mp4 交给 adobe_assemble。要独立调字幕和封面，则把实拍底片、album.mov 和 lyrics.mov 分层导入。先把底片做成 1920×1080，上下各留 120 像素黑边。以画布左上角为原点，唱片层左上角放在 (0, 120)，歌词层放在 (0, 960)。默认中心锚点、100% 缩放时，两层的中心分别是 (480, 540) 和 (960, 1020)。

PR 里用 V1、V2、V3 分别放底片、唱片和歌词。AE 里把歌词放最上面，唱片居中，底片在最下面。三层从同一时间起排，只保留一条对齐的歌曲音轨。不要在已经合成的 final.mp4 上再叠一遍字幕。

当前桥接工具按顺序拼接素材，不会自动堆叠透明层，也不提供 PR 与 AE 的 Dynamic Link。工程会引用原文件，交付时要连同关联媒体一起保留。
