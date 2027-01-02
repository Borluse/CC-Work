# Agent Skills

面向游戏开发与文档工作流的通用 Agent Skills 仓库，通过 `npx skills` 安装使用。

## Skills 一览

| Skill | 说明 | 运行依赖 |
|-------|------|----------|
| [story](#story) | 围绕 `.agent` 文档开展设计、实现与 Review，附带账本与正文检索 CLI 脚本 | Python 3.9+、PyYAML |
| [story-rsi](#story-rsi) | 以 `.agent` 文档与跨主题因果记忆 `.agent/facts.md` 为核心的 RSI 开发工作流（统一 3 态、自主实证探索、第一性原理对抗自进化与隔离验证） | Python 3.9+、PyYAML |
| [pie-log](#pie-log) | 检索 UE 日志（PIE 日志或指定日志文件）的方法与单遍概览脚本 | Python 3.9+（定向检索可配合 `rg`） |
| [portal](#portal) | 通过相对路径调用工程内 `PHEditorPortal` CLI 访问运行中的 UE 编辑器 | 目标 UE 工程内置 `PHEditorPortal` |

## 安装

使用 `npx skills` 安装：

```bash
# 安装全部技能到当前项目
npx skills add Borluse/CC-Work --all

# 全局安装全部技能（对所有项目生效）
npx skills add Borluse/CC-Work --all -g

# 仅安装单个技能（story / story-rsi / pie-log / portal），加 -g 为全局安装
npx skills add Borluse/CC-Work --skill story -g
```

## 目录结构

```text
skills/
├── story/
│   ├── SKILL.md           # 工作流与不变量定义
│   ├── convention.md      # .agent 目录、YAML 账本、状态枚举与 Review 格式约定
│   └── scripts/
│       ├── story.py       # 账本与正文检索 CLI 脚本
│       └── test_story.py  # 单元测试
├── story-rsi/
│   ├── SKILL.md           # 缺口驱动主循环、文档调和与不变量定义
│   ├── convention.md      # .agent 目录、统一 3 态账本、需求点文档骨架与 Review 格式约定
│   └── scripts/
│       ├── story_rsi.py       # 精简 3 态账本与正文检索 CLI 脚本
│       └── test_story_rsi.py  # 单元测试
├── pie-log/
│   ├── SKILL.md           # UE 日志行型、检索流程、噪声判据与 ensure 结构说明
│   └── scripts/
│       ├── pie_log_digest.py      # 单遍流式扫描日志概览 CLI 脚本（纯标准库）
│       └── test_pie_log_digest.py # 单元测试
└── portal/
    └── SKILL.md           # PHEditorPortal CLI 发现、调用与排障约定
```

---

### story

围绕 `.agent` 文档开展设计、实现与 Review，仅在显式点名 `@story` 或说「使用 story」时启用。

- 依赖：Python 3.9+、`PyYAML`（`pip install pyyaml`）
- 账本与检索脚本：

```bash
python skills/story/scripts/story.py --cwd "<项目根绝对路径>" <命令>
```

常用子命令（参数见 `<命令> --help`）：`init`、`search`、`find`、`status`、`milestone`、`next-id`、`set-status`。

运行单元测试：

```bash
python -m unittest discover -s skills/story/scripts -p "test_*.py"
```

---

### story-rsi

借鉴 RSIAgent 思想重构的文档驱动开发工作流，仅在显式点名 `@story-rsi` 或说「使用 story-rsi」时启用。采用统一 3 态（`进行中 / 已完成 / 阻塞`，兼容旧账本写入），以单文件 `.agent/facts.md`（40 条硬上限告警）沉淀跨主题因果记忆，并结合设计/实现双端隔离对抗自进化推进开发。

- 依赖：Python 3.9+、`PyYAML`（`pip install pyyaml`）
- 账本与检索脚本：

```bash
python skills/story-rsi/scripts/story_rsi.py --cwd "<项目根绝对路径>" <命令>
```

常用子命令（参数见 `<命令> --help`）：`init`、`search`、`find`、`status`、`milestone`、`next-id`、`set-status`。

运行单元测试：

```bash
python -m unittest discover -s skills/story-rsi/scripts -p "test_*.py"
```

---

### pie-log

面向大体积 UE / PIE 日志的检索技能（默认设置 `disable-model-invocation: true`，按需显式加载）。先用纯标准库 Python 脚本 `pie_log_digest.py` 单遍流式扫描输出约 60 行概览（类别直方图、源文件直方图、归一化报错签名、多行块、洪峰时段与异常标记），再定向检索关键行。

- 依赖：Python 3.9+（零第三方依赖；后续定向过滤可配合 `rg`）
- 概览脚本：

```bash
python skills/pie-log/scripts/pie_log_digest.py <日志文件> [topN，默认 8]
```

运行单元测试：

```bash
python -m unittest discover -s skills/pie-log/scripts -p "test_*.py"
```

---

### portal

通过相对路径调用目标 UE 工程内的 `Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat` CLI 访问运行中的 UE 编辑器，完成资产、蓝图、关卡、UMG、Niagara、动画与 trace 的查询与受控编辑（默认设置 `disable-model-invocation: true`，由子任务显式加载）。
