---
name: pie-log
description: 检索 UE 日志（PIE 日志或指定日志文件）的方法与命令模板。说明日志行型与分块结构、先跑 Python 概览脚本压规模的流程、按类别/源文件/时间窗/帧号/业务 ID 定位关键行的写法、噪声剔除判据与 ensure 块边界。
disable-model-invocation: true
---

# UE 日志检索

按给定的日志路径、时间窗和排查目标做只读检索。若调用条件不完整，按最可能的范围执行并在结论开头说明假设。

UE 日志单文件可达几十 MB 到几百 MB，不能整份读进上下文。按「先压规模、再定向取内容」两步走，全程只保留定位依据和关键行。

## 日志位置

- 指定了日志文件时，检索该文件；未指定时，检索工程日志目录 `Saved/Logs/`。
- 当前会话日志通常为 `Saved/Logs/<ProjectName>.log`（每次启动覆盖写）；历史日志为同目录 `<ProjectName>-backup-<yyyy.mm.dd-hh.mm.ss>.log`。
- 检索工程日志前先列一次目录（如 `ls -la Saved/Logs` 或 PowerShell `Get-ChildItem Saved/Logs/*.log`），确认实际文件名与最新修改时间，不要猜文件名。
- `cef3-*`、`UnrealVersionSelector-*` 等辅助进程日志通常与游戏逻辑排查无关，优先跳过。

## 先认行型，再写命令

UE 日志混着三种行，命令写错就取不到东西：

1. **正常行**：`[2026.11.20-14.50.41:990][  0]LogGame: [PlayerMgr.cpp:433 HandleSync] Msg[...]`。依次是时间戳、可选帧号、类别、正文。
2. **启动段**：文件开头几百到上千行通常没有时间戳，形如 `LogConfig: CVar ...`。
3. **续行**：protobuf dump、callstack 等未闭合的多行块，没有 `[YYYY.MM.DD-...` 时间戳前缀（注意续行本身仍可能以 `[` 开头，例如 `[Callstack]` 或数组下标，不能只靠 `^\[` 区分正常行与续行）。

两个易踩的坑：

- 帧号定宽到 3 位，写成 `[  0]` 带空格。正则要用 `\[\s*\d+\]`，写 `\[0\]` 会漏掉前导空格的行。
- 帧号在 `0..999` 循环，长日志里同一帧号会回绕几十到数百次。按帧过滤必须叠加时间窗，不能把帧号当唯一键。

## 检索流程：先出概览再取内容

第一步固定跑单遍概览脚本（零第三方依赖，需 Python 3.9+，输出约 60 行）。脚本位于 `<Skill 目录>/scripts/pie_log_digest.py`（`<Skill 目录>` 为本文件所在目录）：

```bash
python "<Skill 目录>/scripts/pie_log_digest.py" <日志文件> [topN，默认 8]
```

它单遍流式扫描并输出：

- **概览**：总行数、带时戳行数、启动段行数、续行行数、Warning/Error/Fatal 总数、时间跨度、帧回绕次数、`Log file open/closed` 完整性标记。
- **类别直方图**：每类的总行数与其中的报错数。两列对照看才能分辨「量大但健康」与「量小但在报错」。
- **源文件直方图**：日志正文前段 `[File.cpp:line Func]` / `File.h:line` 定位头的分布。
- **Warning/Error/Fatal 归一化签名**：将地址、GUID、十六进制串与数字归一化后聚类，快速识别刷屏噪声与高频报错。
- **多行块清单**：按续行数排序的块头行号与块头摘要（续行超过 50 行的块）。
- **每分钟行数**（`MM.DD-HH.MM` 洪峰时段）与 **ensure/fatal 异常标记**（总数及前 15 条行号采样）。

先读这份概览确定排查方向，跳过它直接对全文 `rg` 会反复试错。第二步按概览指的方向定向取内容，单条命令输出控制在 100 行内，不够就收窄条件，不要直接放大 `-m`：

```bash
rg -c 'LogPlayLevel' <日志>                                    # 规模确认
rg -n '^\[2026\.11\.20-14\.5[12]\.' <日志> | head -n 50        # 时间窗取样
rg -n '\[PlayerMgr\.cpp' <日志> | head -n 30                   # 按源文件定位
rg -n 'Msg\[GameEndNtf\]' -A 12 <日志>                         # 按块头取整段（仅块小时用 -A）
rg -n 'LogGame[A-Za-z]+' <日志> | rg -i '<Keyword>'            # 类别与关键字叠加
```

- 项目自建类别不一定带 `Log` 前缀，直接从概览的类别直方图取值，不要假设都形如 `LogXxx`。
- 同一次检索命中多个类别时，先分别计数再决定展开哪一类，不要把整段日志读进上下文。

## 按源文件或函数定位

项目日志常在正文前段带 `[File.cpp:line Func]` 定位头（部分模块前面还可能附带时间或帧号标签）。按业务模块提问（背包、任务、AI、交互、结算、网络同步等）时，优先从概览的源文件直方图挑对应文件名，或直接按源文件名过滤锁定入口函数。

## 在续行块里取字段

续行本身没有时间戳归属头，`-A/-B` 容易截不全，读整块又会淹没上下文：

- 需要整块内容时，直接按概览给出的「块头行号」按行号区间读取。
- 只需要块内特定字段并附带所属头行时，按时间戳头行前缀记录最近一条块头（不要用宽泛的 `^\[`，避免被 `[Callstack]` 覆盖）：

```bash
awk '/^\[[0-9]{4}\.[0-9]{2}\.[0-9]{2}-/ { h=substr($0,1,100); next } /field_a|field_b:/ { print FNR": ["h"] | "$0 }' <日志>
```

对单行 `k=v|k=v|...` 形式的流水日志，直接按字段组合 `rg` 过滤即可，无需展开上下文。

## ID 过滤要带字段名

同一业务实体 ID（玩家 ID、房间 ID、Actor ID 等）在日志中常有多种命名变体（大小写、前缀差异），裸数字又容易误命中其他字段。尽量连带字段名与边界一起匹配（如 `RoomId:<id>`、`PlayerId=<id>`、`Uin\[<id>\]`），同时注意区分不同语义的相似 ID（如逻辑房间 ID 与实例 ID）。

## 先剔除噪声，再找异常

客户端 PIE 日志与专用服务器日志的类别集合、噪声族差异很大，单份日志里可能混有数万条常规 Warning/Error。按判据筛选比死记硬背名单更可靠：

- **同一条签名占该类别报错的大头，且内容只差 ID 与数值** → 多为噪声（例如每 Actor 打印的构造/BeginPlay 日志、每帧组件解析、定时性能统计、流水转储）。
- **单次或极少出现的签名** → 可能是偶发异常，先记录不盲目深挖。
- **含 `Ensure condition failed`、`[Callstack]`、`Fatal error`、`LowLevelFatalError`、`Access violation`、`Assertion failed`、资产或对象丢失** → 优先排查，这类通常是真实问题。
- **已知引擎/插件级常规告警**（如 CVar 重复注册、`No owning connection for actor`、缺少骨骼网格的 Socket 查询等）按频次判断是否与当前问题相关，不必逐条细读。

判崩溃和断言不要只搜 `Error:`——业务代码常把普通失败打成 `Error` 级。排查启动问题优先看无时间戳的启动段，以及 `LogInit`、`LogPluginManager`、`LogPakFile`、`LogPlayLevel`、`PIE:` 前缀。

## ensure 块的结构

一次 Handled ensure 在日志里通常是固定结构，认准边界就不会把上报过程误判成二次崩溃：

1. **符号解析段**：若干 `LogCore: 0x...` 与 `LogStats: FPlatformStackWalk::StackWalkAndDump - ... s`。
2. **触发头**：`=== Handled ensure: ===`，下一行是 `Ensure condition failed: <条件> [File:...][Line: ...]`。条件为 `false` 时，真正的业务说明通常紧跟在其后。
3. **调用栈**：`Stack:` 后跟若干 `[Callstack]` 帧，从业务模块向下排到 `FEngineLoop::Tick` 等引擎帧。第一个业务模块帧通常与上一步 `[File:][Line:]` 一致，即为触发点。
4. **回调与上报收尾**：`LogStats: SubmitErrorReport`、`SendNewReport`、`FDebug::EnsureFailed - X s` 表示 ensure 回调与上报结束，不是二次崩溃；但该耗时可能长达数秒甚至数十秒，本身常是卡顿归因线索。
5. **兜底日志**：ensure 之后业务代码常紧跟一条同类 `Warning`（如 `ensureMsgf` 后的保护分支日志），可用于交叉确认。

定位异常行号时先看概览脚本的「异常标记」段或精确搜索 `=== Handled ensure|Ensure condition failed|FDebug::EnsureFailed`，不要一开始就 `rg -i 'ensure'`——后者会大量误中业务函数名（如 `EnsureDataLoaded`）。

## 边界

- 只读排查：不修改工程文件、不执行版本控制写操作、不启动或操作 Editor。
- 当前 `<ProjectName>.log` 正被 Editor 占用导致读取失败时，改查最新的 `<ProjectName>-backup-*.log`，并在结论中注明实际使用的文件名。

## 交付

输出需包含：

- **结论判断**：正常 / 可疑 / 已定位错误（条件不足时先说明假设）。
- **关键证据**：关键行的 `文件名:行号` 与原文摘要，以及对应的检索命令；命中很多时给「总数 + 代表性 3~10 行」，不贴大段原始日志。概览脚本的直方图计数与归一化签名频次可直接作为量化依据。
