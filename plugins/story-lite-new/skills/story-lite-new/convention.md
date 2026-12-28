# 工作约定

## `.agent` 目录结构

```text
.agent/
├── milestones.yaml
├── library/
│   ├── overall.md
│   └── <主题>.md
└── story/
    ├── quick/
    │   └── <milestone>/
    │       ├── 任务短语.md
    │       └── index.yaml
    └── <slug>/
        ├── 原始需求.md
        ├── 总览.md
        ├── index.yaml
        └── <milestone>/
            ├── 需求N_标题.md
            ├── bug/
            │   └── BugN_标题.md
            └── review/
                ├── 需求N_标题_设计review.md
                └── 需求N_标题_代码review.md
```

- 只用当前项目根下的 `.agent`，可链接到共享文档库。项目根由工作区显式指定，不取 MCP 服务启动目录。
- `<slug>` 是正式主题的短名称，最多 5 个中文词，不带日期前缀；`quick` 是保留名称。

## YAML

`.agent` 只用以下三类 YAML，字段、类型和状态枚举固定，不增加字段。日期用 `YYYY-MM-DD`，空的可选字段省略。编号只取自账本计数器，不扫描目录。

### `.agent/milestones.yaml`

```yaml
current: 切片1
milestones:
  切片1:
    created: 2026-08-05
```

### `.agent/story/<slug>/index.yaml`

```yaml
requirement: 1
bug: 1
items:
  - id: 1
    title: 入口 skill 概念化核心工作流
    milestone: 切片1
    status: 阻塞
    keywords:
      - 自主路由
      - 概念职责
    file: 切片1/需求1_入口skill概念化核心工作流.md
    design_review: 切片1/review/需求1_入口skill概念化核心工作流_设计review.md
    continues: [2]
    continued_by: [3]
    prior_status:
      - 实现中
bugs:
  - id: 1
    title: 入口未被正确加载
    req: 1
    milestone: 切片1
    status: 已验证
    file: 切片1/bug/Bug1_入口未被正确加载.md
```

- `requirement`、`bug` 分别记录已分配的最大需求点编号和 Bug 编号。两类条目的 `id` 为整数，`title`、`milestone` 为非空白字符串，`status` 使用各自的枚举。枚举外的 `status` 不阻塞读取：`init`、`search`、`status` 保留原值展示并在末尾告警，写命令仍拒绝。
- `file`、`design_review`、`code_review` 为相对于主题根 `<slug>` 的路径字符串，使用正斜杠。
- `continues`、`continued_by` 是需求点编号的整数列表，直接编辑，脚本不维护。Bug 的 `req` 为关联需求点的整数编号，无关联时省略。
- `keywords` 仅用于正式需求，是非空白字符串列表。设计完成后从设计文档提取 3–8 个最可能用于检索的短词或短语，保留模块、类和 Skill 原名，不写整句或「需求」「设计」「实现」等泛词。设计实质变化时重新提取并向用户展示差异。

### 正式需求状态

- `待设计`：已在总览中规划并占号，尚无详细设计。
- `设计中`：详细设计已落盘，尚未确认。
- `已确认`：设计已确认，可以进入实现。
- `实现中`：正在修改实际产物。
- `已完成`：实现完成且有验证证据。代码 Review 的发现修复并验证后，也回到这个状态。
- `已Review`：代码 Review 完成，没有需要修复的发现，或发现已记录为暂不处理。
- `阻塞`：临时状态。脚本用 `--status 阻塞` 将当前状态压入 `prior_status`，用 `--restore` 弹出并恢复。栈内元素必须属于对应状态枚举，不手改。

Review 期间不改状态，用 `--review-kind` 和 `--review-path` 登记报告。设计实质变化时旧结论不再适用，回到 `设计中`，用 `--clear-review` 清除报告路径，保留历史文件。其他流转按状态含义判断。

### Bug 状态

- `待确认`：现象已报告，尚未确认属于 Bug。
- `已确认`：确认是行为偏离已确认意图；修复需要改变方案时保持该状态，先完成设计与实现再继续。
- `修复中`、`已修复`、`已验证`：依次表示正在修复、修复完成、修复已被证据验证。

### `.agent/story/quick/<milestone>/index.yaml`

```yaml
items:
  - title: 修复日志输出
    status: 已完成
```

条目只有 `title`（非空白字符串）和 `status`（`待确认`、`已确认` 或 `已完成`，默认 `已确认`）。

## Review 报告

- 按严重程度分组，依次使用 `### 🔴 高`、`### 🟡 中`、`### 🟢 低`；没有发现的等级省略，不虚构空发现。
- 编号从 `R1` 开始，按高到低的顺序在整份报告内连续递增，各等级不重置编号。
- 每条发现至少记录关联文件或范围、问题、原因、影响和建议。
- 复查沿用原报告编号，新增发现从当前最大编号继续，已修复或关闭的发现保留原编号。
