# 基础版安装和第一次试跑

本页介绍如何在本机对音、生成透明层和导出 MP4。无需安装 Adobe 软件、Node.js 或 MCP。若还要让助手操作 PR 或 AE，完成前两节后继续看[完整版安装和联动教程](ADOBE.md)。保留下载的仓库目录，完整版还会用到其中的 `adobe-local.cjs`。

先选用法。想在 Codex 里点名调用，按第一节放好文件。只想自己跑脚本，解压后直接从第二节开始。下文命令在 Windows PowerShell 中执行。

## 1. 把 Skill 放到本机

从 GitHub 下载 ZIP 并解压，找到直接包含 `SKILL.md`、`agents`、`scripts` 和 `references` 的目录。在这个目录打开 PowerShell。

以下命令使用本项目测试机采用的 Codex 个人技能目录。若设置过 `CODEX_HOME`，会优先使用它。已有同名目录时命令会停止，避免覆盖本地改动。

```powershell
$homeDir = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
$dest = Join-Path $homeDir 'skills/wotagei-edit'
if (Test-Path $dest) { throw "已有 $dest，请先备份或选择独立目录试跑" }
if (!(Test-Path './SKILL.md')) { throw '请先进入含 SKILL.md 的目录' }
New-Item -ItemType Directory -Path $dest -Force | Out-Null
Copy-Item -LiteralPath 'SKILL.md','agents','scripts','references','requirements.txt','mcp','adobe-local.cjs','VERSION','CHANGELOG.md' -Destination $dest -Recurse
Set-Location $dest
```

重新打开 Codex，新建会话，输入 `$wotagei-edit` 查看能否选到技能。找不到时，检查目录里有没有多套一层 `wotagei-edit-main`。

使用 DeepSeek Harness 或其他能读文件、运行命令的助手时，也可以直接把解压目录放进独立工作区。新会话里请它读该目录的 `SKILL.md`，按当前任务调用随附脚本。只有文字聊天能力时，可以讨论剪点，无法直接访问本地素材。

## 2. 准备运行环境

建议用 Python 3.12。脚本要求 Python 3.10 或更高版本。安装 [Python](https://www.python.org/downloads/) 和 [FFmpeg](https://ffmpeg.org/download.html) 后，在含有 `requirements.txt` 的目录执行以下命令。若本机用 `py -3` 启动 Python，替换第一行的 `python` 即可。

```powershell
python -m venv .venv
$py = (Resolve-Path '.venv/Scripts/python.exe').Path
& $py -m pip install -r requirements.txt
$ff = (Get-Command ffmpeg -ErrorAction Stop).Source
& $ff -version
& $ff -hide_banner -encoders | Select-String 'libx264|qtrle|aac'
& $py -B -X utf8 scripts/album_cut.py --help
```

看到 inspect、render 两个子命令，说明脚本入口可用。完整合成还要确认上面三个编码器都在。FFmpeg 没加入 PATH 时，直接把 `$ff` 设为本机 ffmpeg.exe 的完整路径。每次新开终端要重新设置 `$py` 和 `$ff`。让助手运行时，也把这两个路径告诉它。

## 3. 用自己的素材对音

把示例路径换成实际路径。原片应有可辨认的现场音乐，歌曲用同一剪辑版本。

```powershell
$video = 'D:/Wota/input.mp4'
$song = 'D:/Wota/music.flac'
& $py -B -X utf8 scripts/sync.py $video $song --picture-zero --refine --ffmpeg $ff
```

查看 `refinement.picture_offset_s` 和各窗口结果。正数表示原片第一帧落在歌曲开始之后。返回 review 或不同窗口互相冲突时，先检查曲版和录音。只分析相机前 30 秒可以加 `--camera-limit 30`。`--limit 30` 会把歌曲也截到前 30 秒，副歌可能根本不在搜索范围里。

## 可选的快速合成

在安装目录运行 `& $py -B -X utf8 scripts/wota.py --help`。看到 prepare、render 和 verify 后，按[快速合成示例](references/fast.md#快速合成)操作。示例中的 python 换成这里的 & $py，并把 $w 指向安装目录里的 scripts/wota.py。基础版无需配置 MCP，也不用下载额外的 audit.py。

需要让客户端通过工具列表调用脚本时，另看 [Wota MCP](mcp/README.md)。要操作桌面软件时，按 [Adobe MCP 教程](ADOBE.md) 配置，两个服务可独立使用。

## 4. 试做 30 秒宽银幕短片

本例适用于 3840×2160、25 fps 恒定帧率的横屏 SDR 实拍，采用第一条相机音轨。歌词文件每行带时间，例如 `[00:12.34]日文原句`。先检查歌曲有没有内嵌方形封面，字体能否显示歌名、歌词和标点。

```powershell
$scan = 'D:/Wota/scan-01'
$take = 'D:/Wota/take-01'
& $py -B -X utf8 scripts/album_cut.py $video $song $scan --frames 750 --ffmpeg $ff inspect
```

打开 `source.jpg` 看人物和光棒的位置，再看 `sync.json`。如果需要逐帧看第 70 至 100 帧，用新目录重跑，在 inspect 后加 `--focus 70 100`。

下面的秒数、帧号和裁框是示例。请用你刚核实的数值替换它们。两组裁框都按原片像素填写，顺序为宽、高、左上角 X、左上角 Y。帧号从 0 算，`--intro` 控制封面持续帧数，`--cut` 指第一帧全景。

```powershell
& $py -B -X utf8 scripts/album_cut.py $video $song $take --frames 750 --ffmpeg $ff render --offset 12.25 --cut 88 --intro 78 --close 2016 882 480 620 --wide 3840 1680 0 230 --lrc 'D:/Wota/song.lrc' --font 'D:/Wota/jp.ttf' --title '歌名' --artist '歌手' --flash
```

`scan-01` 和 `take-01` 须是尚未创建的目录。要再试一版，把末尾编号换成 02。脚本不会覆盖先前结果。

打开 `final.mp4` 带声看全片，再用 `transition.jpg` 逐帧看转场，`overview.jpg` 核对歌词和全景，`checks.json` 查帧数与音频相关性。需要在 PR 中继续调整时，保留 `layers` 目录、原素材和字体。遇到问题可查[分层与对音复核](references/fast.md)。
