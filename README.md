# Agent Skills

面向游戏开发与文档工作流的通用 Agent Skills 仓库，通过 `npx skills` 安装使用。

## Skills 一览

| Skill | 说明 | 运行依赖 |
|-------|------|----------|
| [story](#story) | 围绕 `.agent` 文档开展设计、实现与 Review，附带账本与正文检索 CLI 脚本 | Python 3.9+、PyYAML |
| [pie-log](#pie-log) | 检索 UE 日志（PIE 日志或指定日志文件）的方法与概览压规模脚本 | Bash、awk（gawk）、ripgrep（`rg`） |
| [portal](#portal) | 通过相对路径调用工程内 `PHEditorPortal` CLI 访问运行中的 UE 编辑器 | 目标 UE 工程内置 `PHEditorPortal` |

## 安装

使用 `npx skills` 安装：

```bash
# 安装全部技能到当前项目
npx skills add Borluse/CC-Work --all

# 全局安装全部技能（对所有项目生效）
npx skills add Borluse/CC-Work --all -g

# 仅安装单个技能（story / pie-log / portal），加 -g 为全局安装
npx skills add Borluse/CC-Work --skill story -g
```

## 目录结构

```text
skills/
├── story/
│   ├── SKILL.md           # 工作流与不变量定义
│   ├── convention.md      # .agent 目录、YAML 账本、状态枚举与 Review 格式约定
│   └── scripts/
│       ├── story.py       # 命令行入口
│       ├── story_core.py  # 账本与正文检索核心实现
│       └── test_story.py  # 单元测试
├── pie-log/
│   ├── SKILL.md           # UE 日志行型、检索流程、噪声判据与 ensure 结构说明
│   └── pie-log-digest.sh  # 单遍扫描日志概览脚本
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

### pie-log

面向大体积 UE / PIE 日志的检索技能（默认设置 `disable-model-invocation: true`，由子代理显式加载）。先用 `pie-log-digest.sh` 单遍扫描输出约 60 行概览（类别直方图、源文件直方图、归一化错误签名、多行块与异常标记），再定向检索关键行。

```bash
bash skills/pie-log/pie-log-digest.sh <日志文件> [topN，默认 8]
```

---

### portal

通过相对路径调用目标 UE 工程内的 `Plugins/PHEditorPortal/Tools/StartPHEditorPortalMCP.bat` CLI 访问运行中的 UE 编辑器，完成资产、蓝图、关卡、UMG、Niagara、动画与 trace 的查询与受控编辑（默认设置 `disable-model-invocation: true`，由子任务显式加载）。
