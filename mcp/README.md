# Wota MCP（可选、仅本地 stdio）

`wota_mcp.py` 把 `scripts/wota.py` 的确定性阶段暴露为 MCP 工具，并把 PR/AE 请求转发给已有的 `adobe_local`（AdobeBridge）MCP。它是**可选适配层**：可直接运行 `wota.py`，`SKILL.md` 不要求经过 MCP，不增加调用层级。

## 工具

| 工具 | 对应实现 |
|---|---|
| `wota_inspect` | `wota.py prepare`：探测、对音、全片缩略、起手/切点/裁框建议、`work/plan.jpg` |
| `wota_sync` | `wota.py sync`：全曲搜索、多窗对音、漂移/低置信度摘要 |
| `wota_layers` | `wota.py layers`：生成/复用封面、半张旋转 CD、歌词透明层 |
| `wota_render` | `wota.py render`：缓存感知渲染一次成片、QA 抽帧、可选外部审计、补充验收 |
| `wota_verify` | `wota.py verify`：对已有成片重跑审计与补充验收 |
| `wota_cleanup` | `wota.py clean`：只清已知临时文件 |
| `wota_premiere` | 透传现有 AdobeBridge：`status` / `assemble` / `render` / `open_project` / `preview_status`；组装、打开和渲染可能启动 Adobe |

`wota_analyze` 的构图/亮棒/光弧/切点分析已合并进 `wota_inspect`，避免重复解码；`wota_premiere` 直接复用现有 Adobe MCP，避免重写 PR/AE 工程逻辑。独立工程/新建序列/分层导入/预览仍以既有 `adobe_local` 为准。

## 配置本地客户端

只用命令行剪片可跳过本节。需要支持 stdio 的 MCP 客户端和装好 [Python 依赖](../INSTALL.md) 的解释器。示例路径都要替换为本机绝对路径。

```toml
[mcp_servers.wota_local]
command = "D:/Tools/venv/Scripts/python.exe"
args = ["-B", "-X", "utf8", "D:/Tools/wotagei-edit/mcp/wota_mcp.py"]
```

Codex 可将上面一段加入个人 config.toml。DeepSeek Harness 使用支持 cordis.patch.yml 的配置时，参考 [DSH 示例](cordis.patch.example.yml)，把 <PYTHON_EXE> 和 <SKILL_DIR> 换成实际路径，合并到现有配置。重启客户端后检查工具列表。

为每次调用指定独立 workdir，传入可信的本地计划和素材。服务只使用本地标准输入输出。render、layers 和 verify 会写入项目目录。除非你信任脚本来源，否则不要给 audit 传路径。

## 验证

在仓库根目录运行 `python -B -X utf8 mcp/selftest.py`，应列出七个工具并通过 ping。加 --adobe 可只读检查 Adobe 状态，需要 Node.js。WOTA_NODE 可指定 node 可执行文件。

操作 PR、AE 首选现有 [adobe_local](../ADOBE.md)。如需 wota_premiere 转发写操作，先按完整版教程把桥接脚本放在独立目录，在服务器环境变量 WOTA_ADOBE_BRIDGE 中填入该脚本的绝对路径。遇到 EPERM 时保留现有权限，检查直连服务和[桌面操作流程](../references/desktop-adobe.md)。状态查询成功只表明桥接能响应。
