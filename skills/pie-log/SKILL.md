---
name: pie-log
description: 检索 UE 日志（PIE 日志或指定的日志文件）的方法与命令模板。说明日志行型与分块结构、先跑概览脚本压规模的流程、按类别/源文件/时间窗/帧号/Uin 定位关键行的写法、噪声剔除判据与 ensure 块边界。由 `log` 子代理在启动时注入执行，主会话不自动路由。
disable-model-invocation: true
---

# UE 日志检索

执行者是 `log` 子代理，输入来自调用方 `task` 给出的日志路径、时间窗和要回答的问题。子代理自动退出、无法追问，条件不足时按最可能的读法执行并在结果开头声明假设。

本技能是 `log` 子代理的唯一执行依据：它必须先用 `/skill:pie-log` 加载这份内容再开始检索，不得依 agent 定义的简短正文自行发挥。

日志单文件几十 MB 到几百 MB，不能整份读进上下文。按「先压规模、再定向取内容」两步走，全程只保留定位依据和关键行。

## 日志位置

- 任务指定了日志文件时，检索该文件；未指定时，检索下面的工程日志。
- 当前会话日志：`Saved/Logs/ProjectH.log`，每次启动覆盖写，可达几十 MB。
- 历史日志：同目录 `ProjectH-backup-<yyyy.mm.dd-hh.mm.ss>.log`。
- 检索工程日志前先列一次目录（`fd -e log . Saved/Logs`）确认当前实际有哪些文件与命名变体，不要假设只有上述两种。
- `cef3-*`、`UnrealVersionSelector-*` 等前缀与排查目标无关，不要花时间在它们上面。

## 先认行型，再写命令

UE 日志混着三种行，命令写错就取不到东西：

1. **正常行**：`[2026.11.20-14.50.41:990][  0]CFR: [PHDSAgentMsgHandler.cpp:433 HandleSyncPlayerNtf] Msg[...]`。依次是时间戳、帧号、类别、正文。
2. **启动段**：文件开头几百到上千行没有时间戳，只有 `LogConfig: CVar ...` 这种 `类别: 正文`。
3. **续行**：protobuf dump、callstack 等未闭合的多行块，整行没有 `^[` 前缀。16 MB 的样例里有 6077 行续行，单个 proto 块最长 1443 行。

两个易踩的坑：

- 帧号定宽到 3 位，写成 `[  0]` 带空格。正则要用 `\[\s*\d+\]`，写 `\[0\]` 会漏掉大半。
- 帧号在 0..999 循环（两份样例日志分别在 12 分钟、2 小时内回绕 13 次和 379 次），同一帧号在文件里出现几十次。按帧过滤必须叠加时间窗，不能把帧号当唯一键。

## 检索流程：先出概览再取内容

第一步固定跑概览脚本，16 MB 约 0.8 秒、133 MB 约 10 秒，输出约 60 行。脚本与本文件同目录（`<Skill 目录>` 为本文件所在目录）：

```bash
bash "<Skill 目录>/pie-log-digest.sh" <日志文件> [topN，默认 8]
```

它给出：

- 概览：行数、带时戳行数、启动段行数、续行行数、Warning/Error 总数、日志是否完整（`Log file open/closed` 次数）。
- **类别直方图**：每类的行数，以及其中 Warning+Error 的数量。这两列一起看才知道往哪查——量大的类可能零报错，量小的类可能全在报错。
- **源文件直方图**：日志里 `[File.cpp:line Func]` 定位头的分布。
- **Warning/Error 归一化签名**：把 id 和数值抹掉后聚类，140862 行告警能压到 1377 个签名，前 6 个通常占掉三分之一。
- **多行块清单**：续行数、块头行号、块头（类别 + `File.cpp:行号`）。
- 每分钟行数（找洪峰时段）、ensure/fatal 标记的行号。

先读这份概览决定往哪查，跳过它直接对全文 `rg` 会反复试错。第二步按概览指的方向取内容，单条命令输出控制在 100 行内，不够就换更窄的条件，不要加大 `-m`：

```bash
rg -c 'LogPlayLevel' <日志>                                # 规模确认
rg -n '^\[2026\.11\.20-14\.5[12]\.' <日志> | head -50       # 时间窗取样
rg -n '\[PHBagRecEmitter\.cpp' <日志> | head -30            # 按源文件定位
rg -n 'Msg\[SDsaGameEndNtf\]' -A 12 <日志>                  # 按块头取整段（块小时才用 -A）
rg -n 'LogPH[A-Za-z]+' <日志> | rg -i '<Uin>|giant'         # 类别与关键字叠加
```

- 项目自建类别不一定带 `Log` 前缀：样例里 `CFR` 占 32k 行，另外还有 `PHBagRec`、`GPQuestLog`、`PHAbility`、`CFRSan`。类别名从概览的直方图取，不要假设形如 `LogXxx`。
- 同一次检索里多类别并存时，先分别计数再决定看哪一类，不要把整段日志读进上下文。

## 按源文件或函数定位

带时戳的行里约 70% 带 `[File.cpp:line Func]` 定位头，`GPQuestLog` 这类前面还多一段 `[(Time:...) (Frame:N)]`。按功能提问（背包、任务、怪物、交互、结算、网络同步）时，先按猜测的 Source 文件名过滤一次，命中就锁定文件和函数。概览的源文件直方图已按频次排好，直接挑名字对得上的那个。

## 在续行块里取字段

块内行没有归属头，`-A/-B` 抓不到块首，读整块又会淹没上下文。概览给了块头行号，需要整块时按行号取，需要块内字段时用 awk 把最近一条头行贴上：

```bash
awk '/^\[/ { h=substr($0,1,100); next } /nick_name|hero_id:/ { print FNR": ["h"] | "$0 }' <日志>
```

```bash
rg -n 'Op=BagNode\.RemoveAllItem.*Result=Success' <日志>
```

`PHBagRec` 的正文是 `k=v|k=v|...` 形式，按字段过滤即可，不用看整块。

## id 过滤要带字段名

同一个玩家 Uin 在日志里有 `uin`、`Uin`、`OwnerUin`、`PlayerUin`、`playerId`、`settlementUin` 等十几种写法，裸数字还会命中 proto 里的其他数值字段。能带字段名就带上：`RoomId:1528723621062182272`、`Uin\[1621...\]`、`playerId=1621...`。房间相关还有 `StableRoomId`，两个 id 相差很大但都指向同一局，别混用。

## 先剔除噪声，再找异常

PIE 客户端日志和专用服务器日志的类别集合、噪声族完全不同，同一份日志里也能有十几万行 Warning/Error。判据比清单可靠：

- **同一条签名占该类别 Warning/Error 的大头，且内容只差 id 和数值** → 噪声。典型来源是每 actor 打印一条的构造/BeginPlay/交互半径、每帧一遍的组件解析、定时性能统计（`[ProjectRStat]`、`PrintPerformanceInfo`、`CollectPerPlayerLODDistribution`）、以及 `k=v|k=v` 形式的逐条流水转储。
- **单次或极少出现的签名** → 可能是偶发，先记下不深挖。
- **带 `Ensure condition failed`、`[Callstack]`、`Fatal error`、`Access violation`、资产或对象丢失** → 先看，这类才是真问题。
- 引擎和插件的已知告警（`LogConsoleManager ... already exists`、`[MaterialParamSyncLoad]`、`Dynamic state machine reference creation failed`、`No owning connection for actor`、`GetSocketInfoByName ... No SkeletalMesh`）按出现频次判断，逐条读没有收益。

判崩溃和断言别用 `Error:`——`Error` 级里大半是业务侧自打印。排启动问题看文件开头无时戳的启动段与 `LogInit`、`LogPluginManager`、`LogPakFile`、`LogPlayLevel`、`PIE:` 前缀。

## ensure 块的结构

一次 Handled ensure 在日志里是固定的一段，认准边界就不会把过程日志当成崩溃：

1. 块前：几条 `LogCore: 0x... Dladdr: ...ms` 与 `LogStats: FPlatformStackWalk::StackWalkAndDump - ... s`，是符号解析过程。
2. `=== Handled ensure: ===`，下一行是 `Ensure condition failed: <条件> [File:...][Line: ...]`。条件是 `false` 时真正信息在紧跟的业务消息里。
3. `Stack:`，随后若干 `[Callstack]` 从业务帧往下排到引擎 `FEngineLoop::Tick`、`libc`、`_start`。第一个 `ProjectH!` 帧就是触发点，和上一步的 `[File:][Line:]` 一致。
4. `LogSceneProfile: [Heatmap SceneProfile OnEnsureCrashing]`、`LogStats: SubmitErrorReport`、`SendNewReport`、`FDebug::EnsureFailed - X s`：ensure 回调与上报耗时，不是二次崩溃，块到这里结束。这个耗时可能很长（样例里有 22 秒的一次），本身就是卡顿归因的一条线索。
5. 之后业务代码常再打一条同类 `Warning`（`ensureMsgf` 后的兜底日志），可用来交叉确认同一失败。

拿异常行号时先用精确串 `=== Handled ensure|Ensure condition failed|FDebug::EnsureFailed` 计数，再用 `rg -i 'ensure'` 展开：后者会大量命中 `EnsureSanGlobalDataAssetLoaded`、`EnsureWeaponDamageIndex` 这类函数名。

## 边界

- 只读：不改文件、不执行版本控制操作、不启动或操作 Editor。
- `ProjectH.log` 正被 Editor 写入而读取失败时，改用最新的 `ProjectH-backup-*.log`，并在结论里说明用的是哪份文件。

## 交付

把判断（正常 / 可疑 / 已定位错误）、关键行（`文件名:行号` 加原文）和依据的命令放进 `subagent_done` 的 `summary`，调用方只拿到这部分内容。命中很多时给出「总数 + 代表性 3~10 行」，不贴大段原文。概览里的直方图计数和签名频次可以直接当证据用。
