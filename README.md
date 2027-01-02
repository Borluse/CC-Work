# Story

围绕 `.agent` 文档开展设计、实现与 Review 的通用 Agent Skill，附带 `.agent` 账本与正文检索命令行脚本。

## 目录结构

```text
skills/
└── story/
    ├── SKILL.md           # 工作流与不变量定义
    ├── convention.md      # .agent 目录、YAML 账本、状态枚举与 Review 格式约定
    └── scripts/
        ├── story.py       # 命令行入口
        ├── story_core.py  # 账本与正文检索核心实现
        └── test_story.py  # 单元测试
```

## 运行依赖

- Python 3.9+
- PyYAML（`pip install pyyaml`）

## 使用方式

### 1. 安装 Skill

通过 `npx skills` 安装：

```bash
# 安装到当前项目
npx skills add Borluse/CC-Work --skill story

# 全局安装（对所有项目生效）
npx skills add Borluse/CC-Work --skill story -g
```

该技能不会根据普通对话自动触发，仅在显式点名 `@story` 或说「使用 story」时启用。

### 2. 账本与检索脚本

```bash
python skills/story/scripts/story.py --cwd "<项目根绝对路径>" <命令>
```

常用子命令（详细参数见 `<命令> --help`）：

- `init [slug]`：定位环境、主题与当前 milestone；传入 slug 时输出该主题条目完整字段
- `search <词...>`：按标题与 `keywords` 检索正式主题账本
- `find <词...>`：在 `.agent` 的 Markdown 正文中检索片段
- `status`：按状态分组汇总需求点与 Bug 进度
- `milestone create|use <名称>`：创建或切换 milestone
- `next-id <slug> requirement|bug <标题>`：从账本计数器取号并追加条目
- `set-status`：更新条目状态、`keywords`、Review 路径，解除阻塞或新增 Quick

### 3. 运行测试

```bash
python -m unittest discover -s skills/story/scripts -p "test_*.py"
```
