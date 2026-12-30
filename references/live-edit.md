# PR 原位修改与开场分层

## 同工程修改

先用 adobe_status、pr_connect、pr_list_projects 确认活动路径与 managed，再对目标序列调用 pr_inspect。普通修改留在原序列，需要对照时才在同一工程保留两条序列。工程改名后以后续回读的 project 为准。保存后更新原归档入口，避免每次改稿都复制工程。

Wotagei Preview 1.2.0 对应 editVersion=3。下面的五个接口需要面板和桥接同时更新。先在可丢弃的测试工程执行[实机检查](#实机检查)。旧面板、目标不明、重名、超时或回读异常时停止写入，核对实际状态。不要换 requestId 重发未确认的修改。

所有接口都传 project、sequence、track、index、clip、source、start、end。直接从 pr_inspect 取值，V1 对应 track=0，source 填原片段的 path，clip 填 name，start 和 end 是原样保留的序列秒数。写操作另加唯一 requestId。

| 工具 | 用法 |
|---|---|
| pr_inspect_effects | 只读。可加素材秒数 at，默认素材入点。读出 sourceIn、sourceOut、输入和内嵌 LUT 标识、组件顺序，以及可识别的中英文数值参数。null 表示无法确认。不能据此断言调整层、旁路和嵌套均已核对。 |
| pr_add_lumetri | 仅在原片段没有 Lumetri、主机只匹配一个原生滤镜时追加默认组件。已经有调色时先确认效果顺序，避免叠加还原。 |
| pr_set_lumetri | 每次改一个曝光、对比度、饱和度、高光、阴影、白色或黑色参数。重名时须核对参数位置和分组，无法定位就停。 |
| pr_set_opacity | 静态不传 at。淡入淡出逐点写入素材秒数 at，逐点读回。不要清除原动画。 |
| pr_replace_video | 等长覆盖单个视频片段，不波纹插入。会重置片段属性和效果，仅限明确允许替换且能接受重置时使用。 |

### 参数与关键帧

从同一素材时刻的回读取得 component（组件 index）、parameter（参数 index）、label 和 expected（原 raw），另传新值 value。原生数值的单位以当前 PR 版本实测为准。不能把界面显示的百分比或 dB 直接当作 raw。对于时间变化参数必须传 at，且 sourceIn ≤ at < sourceOut。正向原速时 at = sourceIn + 目标序列秒数 − start。变速或倒放须先核对时间映射。

要求更突出人物和棒子时，先挑黑衣、脸部受光、光棒最高点、低位反光四类帧。确认输入色彩后再小步调对比度和饱和度。看原生参数回读，再对照同帧暗衣纹理、脸部和棒芯。只改原生控制项时不生成整段调色视频。无法定位参数时保留原片和已确认的效果。

### 等长覆盖

新文件须已唯一导入根素材箱。media 填新文件绝对路径，acceptReset 必须为 true。使用可信的 ffprobe.exe，按 WOTA_FFPROBE 绝对路径、桥接根目录、PATH 的顺序查找。只接受单视频流、零起始时间、帧数和时长可核对的恒定帧率素材。未标入出点时使用全长，手动标记时要求零入点，出点和文件全长均与目标时长相同。缺少帧数等元数据的文件会被拒绝。包含音频、数据轨、时码轨或多路视频会被拒绝。为避免误删手工调整，不用于需要保留转场、链接、片段关键帧或效果的剪辑。优先用于单独的标题或透明素材层。替换前核实格式、帧率和同步点。提交后对照全部轨道片段名、素材路径、入场时间和结束时间，再检查新片段的缩放、位置及透明通道。发现异常不要保存或自动重试。

## 实拍与分层

用户要选项时，从实拍可见的动作提出不同构图，再分别确认开场、曲目信息和亮棒切点。只在用户有要求时增加包装。缩放前用 scripts/reframe.py 的 --keep 记录完整光弧、最低鞋尖和移动范围。检查极值和相邻帧，不能仅靠亮度找暗鞋。全程保留原速主轨，改变缩放后重新检查歌词与脚步的间距。

scripts/stage_layers.py 只生成透明 PNG 序列。用相机的精确帧率解释各层，按下例替换字体、尺寸、文案和现场测量值。每次写入新的空路径。要用已有字体且确认其包含全部字形。

```powershell
python scripts/stage_layers.py work/intro --size 3840 2160 --fps 24000/1001 --font C:/Windows/Fonts/yumindb.ttf intro --strike 99 --title "夜の灯" --artist "Preview"
python scripts/stage_layers.py work/line01 --size 3840 2160 --fps 24000/1001 --font C:/Windows/Fonts/yumindb.ttf floor --text "夜の広場で" --frames 72 --box 450 1960 3390 2130 --vanish 1920 1040 --opacity 0.35
```

- 横缝从中心对称展开。strike 是从序列起点算的零基亮棒帧。例中遮罩和曲目信息只有 0 至 98 帧，99 帧起露出完整画面。导入时不要延长尾帧。两层分别放在实拍上方，检视第一帧、最窄处、敲亮前后和题字退场处。
- 地面逐句生成。box 是鞋尖前的安全矩形，顺序为左、上、右、下。vanish 取地砖延长线交点。opacity 是不透明度。把层放在原句起点，跨越敲亮帧的句子在该帧分段，不重复两份字幕。低位光弧擦字时移动或撤下歌词。留足可读时间。
- Windows 分层 XML 使用 file://localhost/ 加盘符和经 URL 编码的正斜杠路径。导入前检查路径是否指向现有文件。导入阻塞时先检查链接媒体弹窗。试版期间保留对照序列用到的渲染。定稿后按[定稿清理与重开验收](archive.md#定稿清理与重开验收)清理，重开同一路径的工程并回读验证。

## 实机检查

1. 在受管测试工程放两段视频和一条独立音乐，记录原轨道及片段时间。
2. 检查效果，添加一次 Lumetri，改一个已核对的参数并回读，再验证第二次追加被拒绝。
3. 在已有素材入点的片段上设两个透明度关键帧，对照效果控件和合成画面。验证错误标签及素材出点被拒绝。
4. 使用无音轨的同长度测试片覆盖，确认相邻剪点和音乐不动，再用不等长和带音频的文件验证拒绝。
5. 保存、重开，核对媒体与参数。离线测试不代替以上步骤。

## 实机结果

Windows，中文 Premiere Pro 26.0.2，面板协议 editVersion=3。使用合成测试图和独立静音轨，不含用户素材。

- 在测试片上读取效果并添加 Lumetri，曝光改为 0.55。重复添加、错误参数名和出点处写入均被拒绝。
- 原速片段的素材入点为 1 秒。在素材时间 1.2 秒和 1.8 秒设不透明度 25 和 95，重开后 1.5 秒读回 60。该主机的不透明度范围为 0 至 100。
- 分别以 25 fps 的 50 帧和 24000/1001 fps 的 48 帧测试等长 MP4 覆盖。替换后回读第二片段起止为 2 至 4 秒、2.002 至 4.004 秒。首段及音轨未移动，保存重开后仍在线。时长不符和含音频的替换请求均被拒绝。
- 在这台主机上，未标记的项目素材入点、出点均返回 -400000 秒。只在两端同时为该值时识别为未标记，并核对文件时长和 PR 解释帧率。其他主机版本、变速、嵌套和第三方效果未覆盖。

Adobe 接口参考：[ComponentParam](https://developer.adobe.com/premiere/uxp/ppro-reference/classes/componentparam/)、[VideoFilterFactory](https://developer.adobe.com/premiere/uxp/ppro-reference/classes/videofilterfactory/)、[SequenceEditor](https://developer.adobe.com/premiere/uxp/ppro-reference/classes/sequenceeditor/)。
