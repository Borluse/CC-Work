---
name: portal
description: 通过相对路径调用 PHEditorPortal CLI 访问运行中的 UE 编辑器，查询与编辑资产、蓝图、关卡、UMG、Niagara、动画与 trace 数据。仅供显式加载本技能的子任务使用。
disable-model-invocation: true
---

# PHEditorPortal UE 编辑器操作

本技能由主代理派发通用子任务时通过 `skills: "portal"` 加载。所有对 UE 的操作（查询与编辑资产、蓝图、关卡、UMG、Niagara、动画以及 trace 分析）均按本技能通过相对路径调用工程内的 PHEditorPortal CLI 执行，不依赖 MCP 服务或 `codemode`。主会话不得直接操作编辑器；收到本技能的子任务自行执行，不得再派发。

仅执行任务明确授权的操作。查询任务只读指定内容；技能未展开、当前工作目录不在目标 UE 工程根目录，或相对路径 `Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat` 不存在/不可执行时，停止并向主代理报告。

## CLI 入口与调用方式

所有命令均在工程根目录下通过稳定入口以相对路径调用（无需本机 Python、venv、.NET 或 MCP 注册；BAT 会自动校验并激活预编译签名 Gateway，再经本地 Bridge 访问运行中的 Editor）：

- Bash：`Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat <命令> [参数...]`
- PowerShell：`& 'Plugins\PHEditorPortal\Tools\StartPHEditorPortalMCP.bat' <命令> [参数...]`

调用任何工具前先确认自己已加载本技能。

1. **发现阶段最多两轮**：先用 `cli list` 把要用的域或关键词一次拿全，再对选中的工具执行 `cli describe` 拿 schema。拿到 schema 后直接发真实调用：
   ```bash
   # 检索真实工具（支持 --domain / --query / --limit 1..50 / --cursor）
   Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat cli list --domain asset --limit 40
   Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat cli list --query "trace" --limit 20

   # 查看单个真实工具的 input_schema
   Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat cli describe --tool-name <real_tool_name>
   ```
2. **真实调用**：直接用 `cli call --tool-name <real_tool_name>` 传真实工具名（无需 `<domain>_tools` 域网关包装），参数按 `cli describe` 给出的 `input_schema` 组装，不要凭印象拼；无参数时可省略 `--args-json`，需要格式化输出可加 `--pretty`：
   ```bash
   Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat cli call --tool-name <real_tool_name> --args-json '{\"key\":\"value\"}'
   ```
3. **参数转义与复杂载荷**：通过 `.bat` 传 `--args-json` 时，JSON 内的双引号须转义为 `\"`（否则会被 Windows 参数解析剥除并报 `INVALID_CLI_ARGUMENTS`）。载荷较大、嵌套较深或包含 `& | < > ^ %` 等 cmd 特殊字符时，改用简短脚本以参数数组直接调用，避免多层引号转义出错。
4. **读取内置 Playbooks**：需要流程指引或复杂 patch 示例时，直接按相对路径渐进读取 `Plugins/PHEditorPortal/Content/Python/ph_editor_portal/data/skills/<playbook_name>/SKILL.md` 及其中引用的 `reference/` 子文档；不要复制 Playbook 到工作区其他目录。
5. **批量查询与输出裁剪**：一次需要多个独立只读查询时，在同一轮或同一脚本内并发执行，避免一条查询一轮往返；在命令行或脚本侧裁剪出结论所需字段，不要把整份原始 JSON 直接打印到上下文导致截断。

## 查询工具选择

- 关卡内的世界对象（刷怪点、Actor 实例、场景与 POI 数据）用 `read_world_model`、`level` / 世界域查询工具、`load_map_poi_region` 这类世界/关卡查询，它们直接读运行中的世界。
- `find_assets` 按包路径检索 `/Game` 下的资产文件。`/Game/__ExternalActors__/` 是每个 Actor 一个文件、总数以十万计的生成物，按 GUID 翻页扫描命中不了任何目标：`package_path_prefix` 指到这类目录只会翻丢几十页，单次耗掉两分钟以上。
- `.utrace` 的帧耗时、调用树与 Timer 统计：先通过 CLI 调用 `animation` 域的 `open_trace_session` 打开会话，再用 `diagnostics` 域工具查询；不要自己拼 `UnrealInsights` 命令行。

## 响应处理与排障

- 响应里 `delivery.mode=file` 表示完整结果已落盘（默认位于 `Saved/PHEditorPortal/MCPResults/`）：用 read / grep 读它给出的绝对路径，不要重跑原工具。若返回 `RESULT_SNAPSHOT_WRITE_FAILED`，原操作（尤其写操作）可能已成功，先确认状态，不要直接重试。
- 报 `instance_mismatch` / `EDITOR_NOT_STARTED` / `BRIDGE_UNAVAILABLE` 时，先单独调用轻量探活确认实例就绪后再发整批查询：
  ```bash
  Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat cli call --tool-name get_editor_status
  ```
- 本机运行多个 Editor 或报多实例冲突时，传 `--args-json '{\"include_instances\":true}'` 查看实例端口；CLI 每次执行为独立进程，需通过单次 `--port <port>` 或 `select-instance --selected-port <port>` 固定目标实例（而非仅会话内生效的 `select_editor`）。
- 链路或运行产物异常时，可用 `Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat inspect` 或 `doctor` 检查启动链和 Bridge 状态。
- `error.expected_payload` 给出正确参数形状时按它纠正后重试一次。
- Editor 未启动时 CLI 仍能执行 `inspect`、`cli list` 与 `cli describe`，但实际 Editor 操作会失败；把这一点写进结论，不要反复重试。

## 写操作

仅在任务明确授权写入时执行写操作。调用写工具前必须先 `cli describe --tool-name <real_tool_name>` 核对 schema，复杂 patch 工具先读对应内置 Playbook 并按 `validate / dry-run -> commit -> readback` 流程执行；删除、覆盖、保存类操作在结论里逐条列出改了哪个资产。

## 交付

把结论、关键事实（资产路径、类、属性值、trace 关键帧）和写操作清单放进 `subagent_done` 的 `summary`；不要把原始 JSON 贴进回复。
