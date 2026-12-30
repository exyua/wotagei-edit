# 按需读、批量算、集中看

主序列跟随光棒主机位相机原片的原生分辨率和精确帧率，动效按独立时间基准制作。模板规格不符时只复用分析和分层步骤。

剪辑、修改和左右对照默认在 Premiere Pro（PR）里打开可编辑序列给用户预览。只有用户明确要求导出视频文件时才导出。预览用分析与分层步骤，跳过整片 render 和依赖成片的 finish，在 PR 时间线核验。

适用于 DeepSeek V4.1 Flash 1214 及其他能读文件和调用工具的模型。先看运行环境实际提供了什么。纯文本模型只读标注与报告。可以看图时查接触表，能播放声音时才写听感。模型没有收到声画就明确剩下的核验。沿用用户指定的处理环境，不自动上传素材。命令在技能目录运行，需 Python 3.10+，另见[依赖](tools.md)。

## 快速合成

适用范围为单机位 16:9 横屏、25 fps 恒定、SDR、无旋转标记、从第一帧起原速连续 4–120 秒。相机第 1 条音轨录到了歌曲，歌曲时长不超过 600 秒，带方形内嵌封面。输出 1920×1080，画面 16:7，含旋转 CD、日文歌词、暖闪和片尾淡出。常规对音、分层、特殊调色或非标准画幅继续用原工具。

### 先看计划图

在独立项目目录运行。替换脚本、素材和字体路径。FFmpeg 可放入 PATH，或用 --ffmpeg 指定。已有本机工具.txt 时也可读其中的 FFmpeg 路径和字体。路径优先采用显式参数，其次是 WOTA_FFMPEG、WOTA_FONT 环境变量。

```powershell
$w = 'D:/Tools/wotagei-edit/scripts/wota.py'
python -B -X utf8 $w prepare camera.mp4 song.flac song.lrc --frames 750 --font 'D:/Fonts/jp.ttf' --work work --out result
```

750 帧为 30 秒。目录中仅有一套素材时，可把上面三个输入文件名替换为 --media-dir 素材。脚本并行对音和解码，生成 work/plan.json、plan.jpg、plan_crops.jpg 和 sync.json。先看两张图，检查封面有没有挡人、起手是否完整、全景能否容纳光弧和脚。亮棒检测偏向暖色，冷色棒、多人、镜头移动或开场已经亮棒都要人工判断。对音出现 review 时按[对音复核](#对音复核)确认，再用 --offset 给出秒数。不要把低置信度候选当成最终剪点。

### 渲染、改动与验收

```powershell
python -B -X utf8 $w render --plan work/plan.json
python -B -X utf8 $w verify --plan work/plan.json
```

render 自带验收。第二条仅在需要单独复查时运行。项目另有可信的验收脚本时，给相应命令加 --audit 和脚本路径，脚本依次接收 FFmpeg、成片、切帧、歌曲入点四个参数，退出码须为零。不要运行来历不明的脚本或计划文件。

查看 result/review.jpg、transition.jpg、overview.jpg 和 verification.txt，overview 底部附带最多十句成片原尺寸歌词条，逐句时点见报告。看不清的地方再定向补帧。再带声复看起手、换向和收势。核对歌词有没有漏句，黑边是否切到手脚。数值检查包含帧数、三段音频相关性、暗帧、淡出和字幕时点，发现问题先排查，不能降低门槛。没有听到原声时明确注明。只有完成目视复核且确需计时，才用 finish --plan work/plan.json --visual-checked。计时前将带时区的 ISO 8601 起始时间写入 start.txt。

- 只改构图可传 --close 或 --wide，顺序为宽、高、左、上，均为偶数且画内 16:7。--cut 指首个全景帧，--intro 指唱片层帧数。每次 render 以原计划加本次参数为准，保留需要的覆盖参数。
- 图层随歌曲、歌词、字体、入点、唱片与排字参数失效。整片另查构图、切点、调色、闪光和工具版本。大文件按路径、大小和修改时间判定变化。替换同名素材却保留了大小与时间时，请换新工作和输出目录重做 prepare。--force 仅强制重新编码。
- sync 可单独查入点，layers 可单独做透明层。clean 只处理带本工具标记的未完成编码，未确认的目录和素材一律保留。可选的 [Wota MCP](../mcp/README.md) 调用相同的本地工具。需要操作 PR 或 AE 优先直连 [Adobe MCP](desktop-adobe.md)。

## 两步合成与复验

仅限从第零帧起、单机位 25 fps CFR、无旋转标记、连续时间戳、常规横屏 SDR、4–120 秒。输入需自行确认，源声第 1 轨用于对齐，歌曲第 1 轨替换现场声，封面取歌曲内嵌正方形图。依赖见下节。范围外继续使用原分层流程。

    python -B -X utf8 scripts/album_cut.py input.mp4 song.flac scan --frames 750 --ffmpeg ffmpeg inspect

并行抽帧和同步。读 scan/source.jpg、sync.json 的 refinement.picture_offset_s、各窗和警告。预期限长相机可报 camera_truncated。歌曲超过 600 秒时追加 --music-limit 实际总秒数并留余量。先看亮棒和最高、最低弧，已知重点区间时 inspect 后可加 --focus 70 100，含首尾，单段最多 40 帧，可重复。不确定时补看原尺寸实拍和连续帧。

    python -B -X utf8 scripts/album_cut.py input.mp4 song.flac take --frames 750 --ffmpeg ffmpeg render --offset 12.25 --cut 88 --intro 78 --close 2016 882 480 620 --wide 3840 1680 0 230 --lrc song.lrc --font jp.ttf --title 歌名 --artist 歌手 --flash

两条命令都用未占用的目录。上面为 3840×2160 示例，按实测替换所有参数。--offset 是画面零点对应的歌曲秒数。--cut 是首帧全景，--intro 为左侧封面层总帧数，可早退让手，不得晚于切点。两组裁框依次是源像素宽、高、左、上，偶数，比例 16:7。实测人物与左侧封面冲突时另排。按需 --gamma 特写值 全景值，默认均 1。--flash 仅在要求短暖闪时启用，检查峰值有无盖住换向。--size、--tracking、--carry 同下节。特殊歌词、艺术字、调色、非标准片尾及其他编码需求走原流程。

成片 H.264 veryfast CRF16、8 编码线程、AAC 320k 48kHz 双声道；末 20 帧整体淡出。检查 checks.json（帧数、首中尾相关、异常暗帧、尾帧）、overview.jpg（每句及动作）、transition.jpg（逐帧）、layers/layers.json 与 LRC。查看原尺寸歌词、封面及转动、弧线与脚下，带声回放，执行另行指定的验收。没有实听须披露。数字通过不能代替实看实听。对照计时从读技能前到最后复验，保留重试，不把脚本秒数当作总时长。

## 对音复核

仅从头开始的 12–120 秒连续实拍，歌曲不超过 600 秒，完整搜索仍不能确定时独立交叉核验：

    python -B -X utf8 scripts/fast_offset.py input.mp4 song.flac --seconds 30 --picture-zero --ffmpeg ffmpeg

多窗搜索仍为候选。遇重复副歌、多峰、漂移、低置信度、版本不符或与原判断冲突时，不直接合成。查原声通道、首音时间戳、曲版、音箱延迟及动作，必要时重选锚点。勿把同一音轨的自相关当作相机同步证据。

## 从歌曲生成透明层

仅在需要专辑、半张旋转 CD 和日文歌词的 1080p 宽幅版使用。需本地 FFmpeg、Pillow、NumPy，有方形内嵌图的音源和 UTF-8 行时间 LRC。保留相机原片。先查首中尾、时基、第一手和文字留白。

    python scripts/sync.py input.mp4 music.flac --picture-zero --refine --ffmpeg ffmpeg
    python scripts/album_layers.py music.flac song.lrc 新目录 日文字体.ttf --title 歌名 --artist 歌手 --fps 25 --frames 750 --intro 80 --offset 12.25 --ffmpeg ffmpeg

参数只是例子。--refine 复用原先解出的 8 kHz 声音，在支持粗匹配的多段里找前后 30 毫秒内的波形相关峰。refinement 为 candidate 时优先检查其 picture_offset_s。粗判有分歧、峰弱或离散时返回 review，回到分段复听与人工比对。不要用采样精度宣称已确定动作瞬间。对齐音频仍须从实际音源按入点另取，--offset 只定位歌词。

--intro 是专辑时长帧数，--frames 是全片帧数。--artist-font 可指定拉丁字体。先比对 layers.json 与 LRC，无假名行默认提示复核，同一时刻取首条含假名的行。手工排好纯日文文件才用 --japanese-only。需要保留上句尾巴加 --carry。--lrc-shift 秒数用于已确认的歌词偏移。歌词建议 --size 36 --tracking 5，--spin 每秒旋转角度。缺字或挤压请换字体重排。

1080p 下上下各留 120 像素黑边，画面内高 840。album.mov 是 960×840 左侧透明层，lyrics.mov 是 1920×120 透明条。主画面设好黑边、特写、全景和闪回后，按以下顺序叠加，最后独立映射对齐音轨。更高分辨率或自定义版式仍按原分层流程制作。

    [base][album]overlay=0:120:eof_action=pass:repeatlast=0[bg];[bg][lyrics]overlay=0:960:eof_action=pass:repeatlast=0[v]

## 每次只取相干的章节

    python -B -X utf8 scripts/lookup.py --list solo music tools
    python -B -X utf8 scripts/lookup.py solo:卡点先选 music:听哪一下 tools:查动作附近
    python -B -X utf8 scripts/lookup.py 流程:工具与交付 整曲:从取样到归档

不确定标题先列目录。输出含来源行号和子标题，重名时加文档名或延长标题。已在上下文中读过的同一版段落直接复用。多任务共用同一组帧率、录像版本和序列原点，变速、换源、变帧率或不同序列要分别核实。可按任务复用下表，空项记未核。帧号从零开始，区间不含尾。

| 段与录次 | 歌曲版本与入点 | 动作及手别 | 实听起音 | A 末手 / B 预备 / 首击 | 旧字净 / 新字起 / 稳 / 退 | 遮挡 | 结论及待核 |
|---|---|---|---|---|---|---|---|
| 自拟示例，同镜 25 fps | 未知 | 低手收、转肩 | 未核 | 176 / 174 / 180 | 175 / 175 / 180 / 204 | 技名 [180,182) | 保留三帧共用动作，移字后再查首击 |

## 一次运行多项检查

只在输入已知、互不依赖时一起算。把下面数组保存到工作目录的新文件 jobs.json，按实况替换标注。第二项特意触发冲突。

```json
[
  {"id":"拍表","tool":"beats","args":["--fps","25","--first","100","--next","260","--count","16","--observe","转肩@2-1=174"]},
  {"id":"首击读全","tool":"handoff","args":["--source","continuous","--action","176","174","180","--title","175","175","180","204","--hide","180","182","--require-full","hit"]}
]
```

    python -B -X utf8 scripts/batch.py jobs.json --workers 3

也可从标准输入读 UTF-8 数组。并发 1 至 4 项，默认 3，每项最多 120 秒。参数逐个写字符串，完整选项名。子任务按原顺序回报。先查每项 ok、returncode、error 和 result.issues，再按需读完整 result。总退出码 1 表示有未过项。示例第二项返回冲突，仍保留 22 帧连续可读的事实。不能因为一个任务失败丢掉其他结果。改动后只重跑受影响的项目。

支持 [beats](tools.md#同一声对动作和技名)、[handoff](tools.md#换技时能不能切和读全) 和 [attacks](tools.md#查动作附近的起音)。后者需要 NumPy 和本地整数 PCM WAV，同一音源优先在一条命令里合并多个 --target。批处理不接受 --csv、--ffmpeg 或任意脚本。压缩音频、视频音轨和写文件需求仍用原工具。候选起音要先复听，确认后再送入下一批。多条时间约束一同交给 title.py --plan 检查，再渲染确认的版本。

## 从全片定位到逐帧取图

同片 2 至 20 页且不超过 360 个采样帧时优先一次解码。仍逐帧核对时间戳，无法合并时回退逐页。失败不交付半张表。检查快不代表可以减少原速复看或跳过关键帧。

    python -B -X utf8 scripts/sample_plan.py --total 600 --fps 60 --span 120 --focus 115 126 --focus 123 130
    python -B -X utf8 scripts/sample_plan.py --total 600 --fps 60 --span 120 --focus 115 126 --focus 123 130 --video preview.mp4 --out-dir check01

第一条只出计划。第二条还需本地 FFmpeg、Pillow 10.1+、同帧率恒定帧率视频和一个未占用的新目录。可用 --ffmpeg 指定程序。核对源帧数和时间基准，分数帧率写实际分数。重点段取并集并向两侧各留一帧，极短空当一并看。普通段按 span 分组，每组最多九格。上例共 62 帧、6 张图，[114,131) 逐帧。sheets.json 写出后按 sheet_frames 读实际帧号，失败时不拿半成品验收。

重点段必须来自原速查看或可靠标注。稀疏图用于浏览，不能排除中间漏手、单帧误字或闪黑。发现相位跳变、棒轨中断或遮挡时，扩到前一次清晰发力和下一次收稳。需要整段逐帧检查时把整个区间列入 focus。用[原工具](tools.md#算帧与逐帧检查)查局部细节和颜色。
