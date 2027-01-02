#!/usr/bin/env python3
"""story 账本与正文检索 CLI：用法 python story.py [--cwd DIR] <命令> ...，详见 <命令> --help。"""

import argparse
import contextlib
import datetime
import hashlib
import os
import re
import sys
import tempfile
import time
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

try:
    import yaml
except ImportError:
    sys.exit("error: 需要 PyYAML，请执行 pip install pyyaml")

# 三类账本允许的状态枚举，须与同级 convention.md 保持一致。
REQUIREMENT_STATUSES = ["待设计", "设计中", "已确认", "实现中", "已完成", "已Review", "阻塞"]
BUG_STATUSES = ["待确认", "已确认", "修复中", "已修复", "已验证"]
QUICK_STATUSES = ["待确认", "已确认", "已完成"]

# 仅正式需求的阻塞状态压入 prior_status，恢复时弹出。
STACKING_STATUSES = ("阻塞",)

# `.agent` 相对路径常量与保留目录名。
QUICK_DIR = "quick"
MILESTONES_PATH = ".agent/milestones.yaml"
STORY_DIR = ".agent/story"

# 单文件排他写锁的等待上限与轮询间隔（秒）。
LOCK_TIMEOUT_SECONDS = 5.0
LOCK_RETRY_SECONDS = 0.05

# 落盘字段顺序即合法字段集合；未列出的键在写回时丢弃。
ITEM_KEY_ORDER = [
    "id", "title", "milestone", "status", "keywords", "file",
    "design_review", "code_review", "continues", "continued_by", "prior_status",
]
BUG_KEY_ORDER = ["id", "title", "req", "milestone", "status", "file"]

# search 检索账本时忽略的高频泛词，避免单独命中干扰排序。
GENERIC_TERMS = {"状态", "review", "设计", "实现", "文档", "需求", "story", "quick"}

# Windows 保留设备名（不区分大小写，匹配前需剥离扩展名）。
WINDOWS_RESERVED = re.compile(r"(?i)^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$")

# 正文检索跳过的目录、单行片段上限与 Markdown 标题匹配模式。
SKIP_DIRS = {".git", "__pycache__"}
SNIPPET_LIMIT = 120
HEADING = re.compile(r"^(#{1,6})\s+(\S.*)$")

# 会写入账本的子命令集合；执行前要求 `.agent` 已存在。
WRITE_COMMANDS = ("milestone", "next-id", "set-status")


# 可预期的业务或格式错误；统一向 stderr 输出 `error: 原因` 并以退出码 1 结束。
class StoryError(Exception):
    pass


# ── 写锁与 YAML 读写 ──────────────────────────────────────────────────────────


# 计算目标账本在系统临时目录中的锁文件路径，按真实路径哈希使外链共用同一把锁。
# 参数 target 为被保护的账本路径；返回锁文件路径。
def lock_path(target):
    key = hashlib.sha1(os.path.realpath(target).lower().encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"story-lock-{key}.lock"


# 对单个账本文件加跨进程排他写锁，覆盖「读入—修改—写回」全过程；超时抛 StoryError。
# 参数 target 为被保护的账本路径。
@contextlib.contextmanager
def file_lock(target):
    handle = open(lock_path(target), "a+b")
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise StoryError(f"等待 {Path(target).name} 的写锁超时，可能有其他进程正在写入")
                time.sleep(LOCK_RETRY_SECONDS)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


# 让 YAML 块状列表相对父键缩进，避免与既有账本格式产生无谓 diff。
class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


# 读取顶层必须是映射的 YAML 文件；空文件视为空映射，解析或类型错误抛 StoryError。
# 参数 path 为文件路径；返回映射，文件不存在时返回 None。
def read_mapping(path):
    if not path.is_file():
        return None
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise StoryError(f"{path} 不是有效 YAML: {error}")
    except (OSError, UnicodeDecodeError) as error:
        raise StoryError(f"无法读取 {path}: {error}")
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        raise StoryError(f"{path} 顶层必须是映射")
    return doc


# 通过同目录临时文件原子写入 YAML，失败时清理临时文件并抛 StoryError。
# 参数 path 为目标文件路径，data 为待序列化的映射（保留插入键序）。
def write_yaml(path, data):
    # width=inf 防止含空格的长标题在 80 列被折行。
    text = yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=float("inf"))
    temp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(temp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp, path)
    except OSError as error:
        temp.unlink(missing_ok=True)
        raise StoryError(f"无法写入 {path}: {error}")


# ── 校验与账本模型 ────────────────────────────────────────────────────────────


# 校验单个路径段，拒绝斜杠、相对目录及 Windows 保留设备名，避免破坏目录结构。
# 参数 label 为错误提示用字段名，value 为待校验文本；返回去首尾空白后的字符串。
def check_segment(label, value):
    text = (value or "").strip()
    if not text or len(re.split(r"[\\/]", text)) != 1 or text in (".", ".."):
        raise StoryError(f"{label} 必须是单个非空路径段，收到 {value!r}")
    if WINDOWS_RESERVED.match(text.split(".")[0]):
        raise StoryError(f"{label} 不能使用 Windows 保留名，收到 {value!r}")
    return text


# 校验正式主题 slug，必须是合法单路径段且不能占用保留名 quick。
# 参数 value 为主题名；返回校验通过的 slug。
def check_slug(value):
    slug = check_segment("slug", value)
    if slug.lower() == QUICK_DIR:
        raise StoryError("slug 'quick' 是 Quick 文档的保留名")
    return slug


# 按固定键序重建条目并省略空值，落实「空的可选字段不写入」且丢弃未定义字段。
# 参数 entry 为原始条目映射，order 为允许的字段顺序；返回规范化条目映射。
def canonical(entry, order):
    out = {}
    source = entry if isinstance(entry, dict) else {}
    for key in order:
        value = source.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            value = [item for item in value if item is not None]
            if not value:
                continue
        elif isinstance(value, str) and not value.strip():
            continue
        out[key] = value
    return out


# 读取账本非负整数计数器（缺省为 0），显式排除 bool 防止 True 被当成 1。
# 参数 path 为账本路径，source 为账本顶层映射，key 为计数器键名；返回整数值。
def read_counter(path, source, key):
    value = source.get(key)
    if value is None:
        return 0
    if type(value) is not int or value < 0:
        raise StoryError(f"{path} 的 {key} 必须是非负整数，收到 {value!r}")
    return value


# 校验并规范化需求、Bug 或 Quick 条目；传入 warnings 时枚举外状态与未定义字段降级告警，否则枚举外状态直接报错。
# 参数 path 为账本路径，source 为顶层映射，key 为列表键，order 为字段顺序，statuses 为合法状态枚举，warnings 为可选告警列表；返回规范化条目列表。
def read_entries(path, source, key, order, statuses, warnings=None):
    raw = source.get(key)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise StoryError(f"{path} 的 {key} 必须是列表")
    entries = []
    for position, item in enumerate(raw, 1):
        where = f"{path} 的 {key} 第 {position} 项"
        if not isinstance(item, dict):
            raise StoryError(f"{where} 必须是映射")
        if "id" in order and type(item.get("id")) is not int:
            raise StoryError(f"{where} 缺少整数 id")
        for field in ("title", "milestone", "status"):
            if field not in order:
                continue
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                raise StoryError(f"{where} 的 {field} 必须是字符串且不能全为空白，收到 {value!r}")
        label = f"id={item['id']}" if "id" in order else f"第 {position} 项"
        if item["status"] not in statuses:
            if warnings is None:
                raise StoryError(f"{where} 的 status 必须是 {' / '.join(statuses)} 之一，收到 {item['status']!r}")
            warnings.append(f"{path} 的 {key} {label} 的 status 不在枚举内，收到 {item['status']!r}")
        if warnings is not None:
            unknown = [k for k in item if k not in order]
            if unknown:
                warnings.append(f"{path} 的 {key} {label} 包含未定义字段 {', '.join(map(str, unknown))}（写回时将丢弃）")

        for field in order:
            value = item.get(field)
            if value is None:
                continue
            if field in ("file", "design_review", "code_review") and not isinstance(value, str):
                raise StoryError(f"{where} 的 {field} 必须是字符串")
            if field == "req" and type(value) is not int:
                raise StoryError(f"{where} 的 req 必须是整数")
            if field not in ("keywords", "continues", "continued_by", "prior_status"):
                continue
            if not isinstance(value, list):
                raise StoryError(f"{where} 的 {field} 必须是列表")
            if field in ("continues", "continued_by") and any(type(v) is not int for v in value):
                raise StoryError(f"{where} 的 {field} 只能包含整数编号")
            if field == "keywords" and any(not isinstance(v, str) or not v.strip() for v in value):
                raise StoryError(f"{where} 的 keywords 只能包含非空白字符串")
            if field == "prior_status" and any(v not in statuses for v in value):
                raise StoryError(f"{where} 的 prior_status 包含无效状态")
        entries.append(canonical(item, order))
    return entries


# 校验同类条目的 id 唯一且计数器不小于已有最大编号，防止 next-id 撞号。
# 参数 path 为账本路径，key 为计数器名，counter 为计数器值，entries 为条目列表。
def check_ids(path, key, counter, entries):
    ids = [entry["id"] for entry in entries]
    if len(set(ids)) != len(ids):
        raise StoryError(f"{path} 中 {key} 的 id 有重复")
    if ids and counter < max(ids):
        raise StoryError(f"{path} 的 {key} 计数器（{counter}）小于已有最大编号（{max(ids)}），请先修正")


# 读取并校验正式主题的 index.yaml，编号仅取账本计数器不扫描目录。
# 参数 root 为项目根路径，slug 为主题名，warnings 为可选告警列表；返回 (账本路径, 是否存在, 账本映射)。
def load_ledger(root, slug, warnings=None):
    path = root / STORY_DIR / slug / "index.yaml"
    source = read_mapping(path) or {}
    if "需求" in source and "requirement" not in source:
        raise StoryError(f"{path} 使用了旧键 需求，请改名为 requirement")
    ledger = {
        "requirement": read_counter(path, source, "requirement"),
        "bug": read_counter(path, source, "bug"),
        "items": read_entries(path, source, "items", ITEM_KEY_ORDER, REQUIREMENT_STATUSES, warnings),
        "bugs": read_entries(path, source, "bugs", BUG_KEY_ORDER, BUG_STATUSES, warnings),
    }
    check_ids(path, "requirement", ledger["requirement"], ledger["items"])
    check_ids(path, "bug", ledger["bug"], ledger["bugs"])
    return path, path.is_file(), ledger


# 写回正式主题账本；items 或 bugs 为空时省略对应键。
# 参数 path 为账本路径，ledger 为规范化后的账本映射。
def save_ledger(path, ledger):
    out = {"requirement": ledger["requirement"], "bug": ledger["bug"]}
    if ledger["items"]:
        out["items"] = ledger["items"]
    if ledger["bugs"]:
        out["bugs"] = ledger["bugs"]
    write_yaml(path, out)


# 读取 milestones.yaml；读取阶段对非法 created 容忍为 None 便于诊断，写回时由 save_milestones 拒绝。
# 参数 root 为项目根路径；返回 (是否存在, current 字符串, {名称: date 或 None})。
def load_milestones(root):
    path = root / MILESTONES_PATH
    source = read_mapping(path) or {}
    raw = source.get("milestones")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise StoryError(f"{path} 的 milestones 必须是映射")
    milestones = {}
    for name, value in raw.items():
        created = value.get("created") if isinstance(value, dict) else None
        if isinstance(created, datetime.datetime):
            created = created.date()
        elif isinstance(created, str):
            try:
                created = datetime.date.fromisoformat(created)
            except ValueError:
                created = None
        elif not isinstance(created, datetime.date):
            created = None
        milestones[str(name)] = created
    current = source.get("current")
    return path.is_file(), str(current) if current is not None else "", milestones


# 写回 milestones.yaml，仅保留 created 字段；任一 created 缺失或非法时拒绝写入。
# 参数 root 为项目根路径，current 为当前里程碑名，milestones 为 {名称: date}。
def save_milestones(root, current, milestones):
    for name, created in milestones.items():
        if created is None:
            raise StoryError(f"{MILESTONES_PATH} 中 {name} 的 created 缺失或不是 YYYY-MM-DD，请先修正")
    write_yaml(root / MILESTONES_PATH, {
        "current": current,
        "milestones": {name: {"created": created} for name, created in milestones.items()},
    })


# 读取指定里程碑的 Quick 账本并校验条目。
# 参数 root 为项目根路径，milestone 为里程碑名，warnings 为可选告警列表；返回 (账本路径, 条目列表)。
def load_quick(root, milestone, warnings=None):
    path = root / STORY_DIR / QUICK_DIR / milestone / "index.yaml"
    source = read_mapping(path) or {}
    return path, read_entries(path, source, "items", ("title", "status"), QUICK_STATUSES, warnings)


# 列出 `.agent/story` 下的正式主题名，排除保留目录 quick 与隐藏目录。
# 参数 root 为项目根路径；返回排序后的 slug 列表。
def list_slugs(root):
    story = root / STORY_DIR
    if not story.is_dir():
        return []
    return sorted(
        entry.name for entry in story.iterdir()
        if entry.is_dir() and entry.name != QUICK_DIR and not entry.name.startswith(".")
    )


# 解析里程碑名：优先使用显式参数，省略时取 milestones.yaml 的 current。
# 参数 root 为项目根路径，explicit 为命令行传入的里程碑名（可为 None）；返回校验通过的里程碑名。
def resolve_milestone(root, explicit):
    if explicit is not None:
        return check_segment("milestone", explicit)
    exists, current, _ = load_milestones(root)
    if not exists or not current:
        raise StoryError(f"没有 current milestone：请创建 {MILESTONES_PATH} 或显式传入 --milestone")
    return check_segment("milestone", current)


# ── 状态流转、检索打分与渲染 ──────────────────────────────────────────────────


# 计算一次状态变更后的 (status, prior_status)：进入阻塞压栈、重复阻塞不压栈、写入普通状态清栈、restore 弹栈。
# 参数 status 为当前状态，stack 为当前 prior_status，target 为目标状态，restore 为是否恢复；返回 (新状态, 新栈)。
def transition(status, stack, target, restore):
    stack = list(stack or [])
    if restore:
        if not stack:
            raise StoryError("prior_status 为空，没有可恢复的状态")
        return stack.pop(), stack
    if target in STACKING_STATUSES:
        if status and status != target:
            stack.append(status)
        return target, stack
    return target, []


# 切分检索式为去重小写词元，丢弃单字词；filter_generic 为真时同时过滤泛词。
# 参数 query 为检索词列表，filter_generic 控制是否过滤 GENERIC_TERMS；返回有效词元列表。
def tokenize(query, filter_generic=True):
    tokens = []
    for raw in re.split(r"[\s,，、;；/|]+", " ".join(query)):
        token = re.sub(r"\s+", "", raw).lower()
        if len(token) < 2 or token in tokens or (filter_generic and token in GENERIC_TERMS):
            continue
        tokens.append(token)
    return tokens


# 按 keywords 精确/包含、标题全等/包含、主题名包含的权重为账本条目打分。
# 参数 entry 为账本条目，slug 为主题名，tokens 为有效词元列表；返回整数得分（0 表示未命中）。
def score_entry(entry, slug, tokens):
    title = re.sub(r"\s+", "", entry.get("title", "")).lower()
    keywords = [re.sub(r"\s+", "", str(word)).lower() for word in entry.get("keywords", [])]
    slug_lower = slug.lower()
    score = 0
    for token in tokens:
        if token in keywords:
            score += 4
        elif any(token in word for word in keywords):
            score += 2
        if title == token:
            score += 3
        elif token in title:
            score += 2
        if token in slug_lower:
            score += 1
    return score


# 将条目中非空的可选字段渲染为 ` 键=值` 片段，列表用逗号连接。
# 参数 entry 为账本条目，fields 为按输出顺序排列的字段名元组；返回以空格开头或为空的字符串。
def entry_details(entry, fields):
    parts = []
    for name in fields:
        value = entry.get(name)
        if value is None:
            continue
        rendered = ",".join(map(str, value)) if isinstance(value, list) else str(value)
        parts.append(f" {name}={rendered}")
    return "".join(parts)


# ── 正文检索 ──────────────────────────────────────────────────────────────────


# 递归列出 `.agent` 下所有 Markdown 文件，按真实目录路径去重以剪断符号链接/目录联接回环。
# 参数 agent 为 `.agent` 目录路径；返回排好序的文件绝对路径列表。
def walk_md(agent):
    found = []
    seen = set()
    for dirpath, dirnames, filenames in os.walk(agent, followlinks=True):
        real = os.path.realpath(dirpath)
        if real in seen:
            dirnames[:] = []
            continue
        seen.add(real)
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
        found.extend(os.path.join(dirpath, name) for name in filenames if name.lower().endswith(".md"))
    return sorted(found)


# 直接扫描 `.agent` 下的 Markdown 正文并按文件聚合命中：标题行权重 3，正文行权重 1。
# 参数 agent 为 `.agent` 目录路径，tokens 为有效词元，slug 与 milestone 为可选路径过滤；返回 (命中列表, 跳过文件数)。
def search_docs(agent, tokens, slug=None, milestone=None):
    slug_prefix = f"story/{slug}/" if slug else None
    results = []
    skipped = 0
    for path in walk_md(agent):
        rel = Path(path).relative_to(agent).as_posix()
        if slug_prefix and not rel.startswith(slug_prefix):
            continue
        if milestone:
            parts = rel.split("/")
            if len(parts) < 4 or parts[0] != "story" or parts[2] != milestone:
                continue
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            skipped += 1
            continue
        heads = []
        score = 0
        matches = []
        for number, line in enumerate(text.splitlines(), 1):
            heading = HEADING.match(line) if line.startswith("#") else None
            if heading:
                level = len(heading.group(1))
                del heads[level - 1:]
                heads.append(heading.group(2).strip())
            lower = line.lower()
            if not any(token in lower for token in tokens):
                continue
            score += 3 if heading else 1
            compact = re.sub(r"\s+", " ", line).strip()
            snippet_text = compact if len(compact) <= SNIPPET_LIMIT else compact[:SNIPPET_LIMIT] + "…"
            matches.append({"heading": " › ".join(heads[-2:]), "line": number, "snippet": snippet_text})
        if score:
            results.append({"rel": rel, "score": score, "matches": matches})
    results.sort(key=lambda item: (-item["score"], item["rel"]))
    return results, skipped


# ── 子命令 ────────────────────────────────────────────────────────────────────


# 定位工作环境、当前里程碑与主题列表；传入 slug 时输出该主题条目的完整字段，缺失只告警不代建。
# 参数 root 为项目根路径，args 为命令行参数对象。
def cmd_init(root, args):
    agent_exists = (root / ".agent").is_dir()
    ms_exists, current, milestones = load_milestones(root)
    slugs = list_slugs(root)
    warnings = []

    print(f"cwd {root.as_posix()}")
    print(f"agent {'yes' if agent_exists else 'no'}")
    print(f"current {current or '-'}")
    print("milestones " + (" ".join(f"{name}({created or '-'})" for name, created in milestones.items()) or "-"))
    print("topics " + (" ".join(slugs) or "-"))

    if current:
        try:
            safe_current = check_segment("current", current)
        except StoryError as error:
            warnings.append(f"{MILESTONES_PATH} 的 {error}")
        else:
            _, quick = load_quick(root, safe_current, warnings)
            print(f"quick {safe_current}: " + (", ".join(item["title"] for item in quick) or "-"))

    if not agent_exists:
        warnings.append("工作目录下没有 .agent，先创建它再继续")
    elif not ms_exists:
        warnings.append(f"缺少 {MILESTONES_PATH}，需要确认当前 milestone 后创建")
    elif current not in milestones:
        warnings.append(f"milestones.yaml 的 current（{current or '空'}）不在 milestones 中")

    if args.slug is not None:
        slug = check_slug(args.slug)
        if slug not in slugs:
            warnings.append(f"没有正式主题 {slug}；现有主题：{' '.join(slugs) or '（无）'}")
        else:
            _, _, ledger = load_ledger(root, slug, warnings)
            base = f"{STORY_DIR}/{slug}"
            target = f"{base}/{current}" if current else "-"
            print(f"topic {slug} root={base} ledger={base}/index.yaml dir={target}")
            for item in ledger["items"]:
                print(
                    f"{item['id']} {item['title']} {item['status']}"
                    + entry_details(item, ("milestone", "file", "keywords", "continues", "continued_by",
                                           "design_review", "code_review", "prior_status"))
                )
            for bug in ledger["bugs"]:
                print(f"bug{bug['id']} {bug['title']} {bug['status']}" + entry_details(bug, ("milestone", "req", "file")))
    for warning in warnings:
        print(f"! {warning}")


# 在正式主题账本中检索需求点与 Bug，按得分降序输出；Bug 使用 slug/bugN 标签且同分排在需求点之后。
# 参数 root 为项目根路径，args 为命令行参数对象。
def cmd_search(root, args):
    tokens = tokenize(args.query, filter_generic=True)
    if not tokens:
        raise StoryError("检索式没有有效词元：单字与泛词不参与匹配，请给出更具体的主题词")
    if args.limit < 1:
        raise StoryError("--limit 必须是正整数")
    slugs = [check_slug(args.slug)] if args.slug else list_slugs(root)
    hits = []
    warnings = []
    for slug in slugs:
        _, exists, ledger = load_ledger(root, slug, warnings)
        if not exists:
            continue
        for is_bug, entries in ((False, ledger["items"]), (True, ledger["bugs"])):
            for item in entries:
                if args.status and item.get("status") != args.status:
                    continue
                score = score_entry(item, slug, tokens)
                if score > 0:
                    hits.append((score, slug, is_bug, item))
    hits.sort(key=lambda hit: (-hit[0], hit[1], hit[2], hit[3]["id"]))
    if not hits:
        print("无命中")
    else:
        for _, slug, is_bug, item in hits[:args.limit]:
            label = f"{slug}/bug{item['id']}" if is_bug else f"{slug}/{item['id']}"
            print(f"{label} {item.get('title', '')} [{item.get('status', '')}·{item.get('milestone', '')}] {item.get('file', '-')}")
        if len(hits) > args.limit:
            print(f"! 共 {len(hits)} 条命中，仅显示前 {args.limit} 条")
    for warning in warnings:
        print(f"! {warning}")


# 在 `.agent` 下所有 Markdown 正文中检索词元（不过滤账本泛词），按文件聚合输出命中行与章节路径。
# 参数 root 为项目根路径，args 为命令行参数对象。
def cmd_find(root, args):
    tokens = tokenize(args.query, filter_generic=False)
    if not tokens:
        raise StoryError("检索式没有有效词元：单字不参与匹配，请给出更具体的词")
    if args.limit < 1:
        raise StoryError("--limit 必须是正整数")
    if args.hits < 1:
        raise StoryError("--hits 必须是正整数")
    agent = root / ".agent"
    if not agent.is_dir():
        raise StoryError(f"{agent} 不存在，无法检索文档")
    slug = check_slug(args.slug) if args.slug else None
    milestone = check_segment("milestone", args.milestone) if args.milestone else None
    results, skipped = search_docs(agent, tokens, slug=slug, milestone=milestone)
    if not results:
        print("无命中")
    else:
        for item in results[:args.limit]:
            print(f"{item['rel']} {item['score']}")
            for hit in item["matches"][:args.hits]:
                head = f"{hit['heading']} " if hit["heading"] else ""
                print(f"  {head}{hit['line']}: {hit['snippet']}")
        if len(results) > args.limit:
            print(f"! 共 {len(results)} 个文件命中，仅显示前 {args.limit} 个")
    if skipped:
        print(f"! 跳过 {skipped} 个无法读取的文件")


# 按状态分组汇总正式主题与/或 Quick 条目；枚举外状态与未定义字段在末尾告警，不中断读取。
# 参数 root 为项目根路径，args 为命令行参数对象。
def cmd_status(root, args):
    rows = []
    warnings = []
    milestone_filter = check_segment("milestone", args.milestone) if args.milestone is not None else None
    if args.kind != "quick":
        slugs = [check_slug(args.slug)] if args.slug else list_slugs(root)
        for slug in slugs:
            _, exists, ledger = load_ledger(root, slug, warnings)
            if not exists:
                continue
            for item in ledger["items"]:
                if milestone_filter and item.get("milestone") != milestone_filter:
                    continue
                rows.append((item.get("status", ""), f"{slug}/{item['id']}", item.get("title", ""), item.get("prior_status")))
            for bug in ledger["bugs"]:
                if milestone_filter and bug.get("milestone") != milestone_filter:
                    continue
                rows.append((bug.get("status", ""), f"{slug}/bug{bug['id']}", bug.get("title", ""), None))
    if args.kind != "formal":
        _, current, _ = load_milestones(root)
        milestone = milestone_filter or (check_segment("current", current) if current else "")
        if not milestone:
            if args.kind == "quick":
                raise StoryError("无法汇总 Quick：milestones.yaml 里没有 current milestone")
            warnings.append("跳过 Quick 汇总：milestones.yaml 里没有 current milestone")
        else:
            _, quick = load_quick(root, milestone, warnings)
            rows.extend((item.get("status", ""), "quick", item["title"], None) for item in quick)
    if not rows:
        print("无条目")
    else:
        groups = {}
        for status, label, title, stack in rows:
            groups.setdefault(status, []).append((label, title, stack))
        for status, entries in sorted(groups.items(), key=lambda pair: -len(pair[1])):
            print(f"{status} {len(entries)}")
            for label, title, stack in entries:
                note = f" (进入前: {'→'.join(map(str, stack))})" if stack else ""
                print(f"  {label} {title}{note}")
    for warning in warnings:
        print(f"! {warning}")


# 创建或切换里程碑；不主动建目录，目录在写文档时按需生成。
# 参数 root 为项目根路径，args 为命令行参数对象。
def cmd_milestone(root, args):
    name = check_segment("name", args.name)
    with file_lock(root / MILESTONES_PATH):
        _, current, milestones = load_milestones(root)
        if args.action == "create":
            if name in milestones:
                raise StoryError(f"milestone {name!r} 已存在于 {MILESTONES_PATH}")
            milestones[name] = datetime.date.today()
            if not args.no_switch or not current:
                current = name
            save_milestones(root, current, milestones)
            print(f"milestone {name} created current={current}")
        else:
            if name not in milestones:
                raise StoryError(f"milestone {name!r} 不存在于 {MILESTONES_PATH}，请先 create")
            save_milestones(root, name, milestones)
            print(f"current {name}")


# 从账本计数器取号并追加需求点或 Bug 条目，将 --file 中的 {id} 替换为新编号并统一为正斜杠。
# 参数 root 为项目根路径，args 为命令行参数对象。
def cmd_next_id(root, args):
    slug = check_slug(args.slug)
    if not args.title.strip():
        raise StoryError("title 不能为空")
    if args.kind == "requirement" and args.req is not None:
        raise StoryError("--req 只适用于 bug")
    milestone = resolve_milestone(root, args.milestone)
    allowed = BUG_STATUSES if args.kind == "bug" else REQUIREMENT_STATUSES
    status = args.status or ("已确认" if args.kind == "bug" else "待设计")
    if status not in allowed:
        raise StoryError(f"status 必须是 {' / '.join(allowed)} 之一，收到 {status!r}")
    path = root / STORY_DIR / slug / "index.yaml"
    with file_lock(path):
        ledger = load_ledger(root, slug)[2]
        new_id = ledger[args.kind] + 1
        file = args.file.replace("\\", "/").replace("{id}", str(new_id)) if args.file else None
        if args.kind == "bug":
            ledger["bugs"].append(canonical({
                "id": new_id, "title": args.title, "req": args.req,
                "milestone": milestone, "status": status, "file": file,
            }, BUG_KEY_ORDER))
        else:
            ledger["items"].append(canonical({
                "id": new_id, "title": args.title,
                "milestone": milestone, "status": status, "file": file,
            }, ITEM_KEY_ORDER))
        ledger[args.kind] = new_id
        save_ledger(path, ledger)
    print(f"{args.kind} {new_id} {slug} {status}" + (f" {file}" if file else ""))


# 更新正式需求、Bug 或 Quick 条目的状态、keywords 与 Review 路径；Quick 可通过 --create 新增。
# 参数 root 为项目根路径，args 为命令行参数对象。
def cmd_set_status(root, args):
    if args.restore and args.status:
        raise StoryError("--restore 与 --status 互斥")
    if args.create and args.kind != "quick":
        raise StoryError("--create 只适用于 quick")
    has_extra = args.keywords is not None or args.review_kind or args.review_path or args.clear_review
    if not args.restore and not args.status and not has_extra and not args.create:
        raise StoryError("至少给出 --status、--restore、--keywords、--review-*、--clear-review 或 --create 之一")
    if bool(args.review_kind) != bool(args.review_path):
        raise StoryError("--review-kind 与 --review-path 必须同时给出")

    if args.kind == "quick":
        set_quick_status(root, args, has_extra)
        return

    if args.restore and args.kind != "requirement":
        raise StoryError("--restore 只适用于 requirement")
    if args.keywords is not None and args.kind != "requirement":
        raise StoryError("--keywords 只适用于 requirement")
    if (args.review_kind or args.clear_review) and args.kind != "requirement":
        raise StoryError("Review 路径字段只适用于 requirement")
    if not args.slug or args.id is None:
        raise StoryError(f"kind {args.kind} 需要 --slug 与 --id")

    slug = check_slug(args.slug)
    path = root / STORY_DIR / slug / "index.yaml"
    with file_lock(path):
        _, exists, ledger = load_ledger(root, slug)
        if not exists:
            raise StoryError(f"{path} 不存在，请先用 next-id 建立条目")
        is_bug = args.kind == "bug"
        entries = ledger["bugs"] if is_bug else ledger["items"]
        order = BUG_KEY_ORDER if is_bug else ITEM_KEY_ORDER
        index = next((i for i, entry in enumerate(entries) if entry["id"] == args.id), None)
        if index is None:
            raise StoryError(f"{path} 中没有 {args.kind} {args.id}")

        entry = dict(entries[index])
        if args.restore or args.status:
            allowed = BUG_STATUSES if is_bug else REQUIREMENT_STATUSES
            if not args.restore and args.status not in allowed:
                raise StoryError(f"status 必须是 {' / '.join(allowed)} 之一，收到 {args.status!r}")
            entry["status"], entry["prior_status"] = transition(
                entry.get("status", ""), entry.get("prior_status"), args.status, args.restore
            )
        if args.keywords is not None:
            words = []
            for word in re.split(r"[,，]", args.keywords):
                word = word.strip()
                if word and word not in words:
                    words.append(word)
            entry["keywords"] = words
        if args.clear_review:
            entry.pop("design_review", None)
            entry.pop("code_review", None)
        if args.review_kind:
            review_field = "design_review" if args.review_kind == "design" else "code_review"
            entry[review_field] = args.review_path.replace("\\", "/")
        entries[index] = canonical(entry, order)
        save_ledger(path, ledger)

        final = entries[index]
        label = f"bug{args.id}" if is_bug else str(args.id)
        stack = final.get("prior_status")
        note = f" (进入前: {'→'.join(map(str, stack))})" if stack else ""
        print(f"{slug}/{label} {final['status']}{note}")


# 更新或新增 Quick 条目；Quick 只有 title 与 status，新增时状态缺省为已确认。
# 参数 root 为项目根路径，args 为命令行参数对象，has_extra 标记是否传入了 Quick 不支持的字段参数。
def set_quick_status(root, args, has_extra):
    if args.restore or has_extra:
        raise StoryError("Quick 条目只有 title 与 status，只支持 --status 与 --create")
    if not args.title or not args.title.strip():
        raise StoryError("kind quick 需要 --title")
    milestone = resolve_milestone(root, args.milestone)
    path = root / STORY_DIR / QUICK_DIR / milestone / "index.yaml"
    with file_lock(path):
        items = load_quick(root, milestone)[1]
        item = next((entry for entry in items if entry["title"] == args.title), None)
        if args.create:
            if item is not None:
                raise StoryError(f"{path} 中已有标题为 {args.title!r} 的 Quick 条目")
            item = {"title": args.title}
            items.append(item)
        elif item is None:
            raise StoryError(f"{path} 中没有标题为 {args.title!r} 的 Quick 条目")
        elif not args.status:
            raise StoryError("kind quick 需要 --status")
        target = args.status or "已确认"
        if target not in QUICK_STATUSES:
            raise StoryError(f"status 必须是 {' / '.join(QUICK_STATUSES)} 之一，收到 {target!r}")
        item["status"] = target
        write_yaml(path, {"items": items})
        print(f"quick {args.title} {item['status']}")


# ── CLI 解析与入口 ────────────────────────────────────────────────────────────


# 将参数用法错误统一为 `error: 原因` 并返回退出码 1，与业务错误渠道保持一致。
class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(1, f"error: {message}\n")


# 构建命令行解析器与全部子命令定义。
# 返回配置好的 _Parser 实例。
def build_parser():
    parser = _Parser(prog="story.py", description="story 账本脚本")
    parser.add_argument("--cwd", help="工作目录，默认当前目录；.agent 固定在其根部")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="定位工作环境，可选给出 slug 定位已有主题")
    p.add_argument("slug", nargs="?")

    p = sub.add_parser("search", help="检索正式主题的需求点与 Bug")
    p.add_argument("query", nargs="+")
    p.add_argument("--slug")
    p.add_argument("--status")
    p.add_argument("--limit", type=int, default=10)

    p = sub.add_parser("find", help="在 .agent 的 md 正文里检索")
    p.add_argument("query", nargs="+")
    p.add_argument("--slug")
    p.add_argument("--milestone")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--hits", type=int, default=3)

    p = sub.add_parser("status", help="按状态分组汇总")
    p.add_argument("--kind", choices=["formal", "quick", "all"], default="formal")
    p.add_argument("--slug")
    p.add_argument("--milestone")

    p = sub.add_parser("milestone", help="创建或切换 milestone")
    p.add_argument("action", choices=["create", "use"])
    p.add_argument("name")
    p.add_argument("--no-switch", action="store_true", help="create 时不切换 current")

    p = sub.add_parser("next-id", help="取号并追加条目")
    p.add_argument("slug")
    p.add_argument("kind", choices=["requirement", "bug"])
    p.add_argument("title")
    p.add_argument("--milestone")
    p.add_argument("--status", help="requirement 默认 待设计，bug 默认 已确认")
    p.add_argument("--file", help="文档相对主题根的路径，其中的 {id} 替换为新编号")
    p.add_argument("--req", type=int, help="仅 bug：关联需求点编号，无关联时省略")

    p = sub.add_parser("set-status", help="更新状态、keywords、Review 路径")
    p.add_argument("--kind", required=True, choices=["requirement", "bug", "quick"])
    p.add_argument("--slug")
    p.add_argument("--id", type=int)
    p.add_argument("--title", help="仅 quick：以标题定位条目")
    p.add_argument("--milestone", help="仅 quick：省略取 current")
    p.add_argument("--status")
    p.add_argument("--create", action="store_true", help="仅 quick：新增条目，状态缺省为 已确认")
    p.add_argument("--restore", action="store_true", help="仅 requirement：弹出 prior_status 栈顶写回 status")
    p.add_argument("--keywords", help="逗号分隔，整体替换；空串删除该字段")
    p.add_argument("--review-kind", choices=["design", "code"])
    p.add_argument("--review-path")
    p.add_argument("--clear-review", action="store_true", help="删除 design_review 与 code_review，历史报告文件保留")
    return parser


COMMANDS = {
    "init": cmd_init,
    "search": cmd_search,
    "find": cmd_find,
    "status": cmd_status,
    "milestone": cmd_milestone,
    "next-id": cmd_next_id,
    "set-status": cmd_set_status,
}


# CLI 主入口：解析参数、校验 `.agent` 目录前置并捕获 StoryError/OSError 转为退出码 1。
# 参数 argv 为可选参数列表（默认取 sys.argv）；返回进程退出码。
def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    root = Path(args.cwd or os.getcwd()).resolve()
    try:
        if args.command in WRITE_COMMANDS and not (root / ".agent").is_dir():
            raise StoryError(f"{root / '.agent'} 不存在，请先创建 .agent 目录（脚本不代为创建）")
        COMMANDS[args.command](root, args)
    except (StoryError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
