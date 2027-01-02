#!/usr/bin/env python3
"""UE 日志单遍规模概览 CLI：用法 python pie_log_digest.py <logfile> [topN]。

统计时序范围、类别与报错分布、源定位头分布、归一化报错签名、多行块、帧回绕、
每分钟洪峰以及 ensure/fatal 异常标记，用于在定向检索前压低上下文规模。
"""

import argparse
from collections import Counter
import os
import re
import sys

# 多行块进入清单的最小续行数阈值。
MULTILINE_THRESHOLD = 50

# 异常标记采样保留条数与单行输出截断上限（按 Unicode 字符计数）。
MAX_ANOMALY_SAMPLES = 15
MAX_ANOMALY_LINE_LEN = 170

# 类别名最大长度与合法字符集（防止正文带冒号被误当类别）。
MAX_CATEGORY_LEN = 64
CATEGORY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

# 仅对命中 Warning/Error/Fatal 的短窗口运行归一化正则，避免误伤正常英文词。
HEX_LITERAL_RE = re.compile(r"\b0[xX][0-9a-fA-F]+\b")
GUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
MIXED_HEX_RE = re.compile(
    r"\b(?=[0-9a-fA-F]*[0-9])(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}\b"
)
NUMBER_RE = re.compile(r"\d+")

# 一次 Handled ensure 通常包含前 3 个标记行，输出时同时提示计数不等于发生次数。
ANOMALY_RE = re.compile(
    r"=== Handled ensure"
    r"|Ensure condition failed"
    r"|FDebug::EnsureFailed"
    r"|LowLevelFatalError"
    r"|Fatal error"
    r"|Access violation"
    r"|Assertion failed"
    r"|=== Critical error"
    r"|LogAssert"
    r"|Check failed"
)


# 将报错正文前段中的地址、GUID、混合十六进制串与数字归一化为占位符，以便聚类同类签名。
# 参数 text 为待归一化的报错正文片段；返回归一化后的签名字符串。
def normalize_signature(text):
    sig = GUID_RE.sub("<GUID>", text)
    sig = HEX_LITERAL_RE.sub("<HEX>", sig)
    sig = MIXED_HEX_RE.sub("<HEX>", sig)
    return NUMBER_RE.sub("<n>", sig)


# 从正文前段窗口提取 `[File.cpp:line ...]` 或 `File.h:line` 形式的源定位信息。
# 参数 window 为正文前段窗口；返回 `(文件名, 行号字符串)`，未命中时返回 `(None, "")`。
def extract_source_loc(window):
    pos = window.find(".cpp:")
    ext_len = 4
    if pos == -1:
        pos = window.find(".h:")
        ext_len = 2
    if pos <= 0:
        return None, ""

    # 仅向前扫描合法文件名字符（最多 80 字符），避免在长行上做复杂正则回溯。
    start = pos
    limit = max(0, pos - 80)
    while start > limit:
        ch = window[start - 1]
        if ch.isalnum() or ch in ("_", "-"):
            start -= 1
        else:
            break
    if start == pos:
        return None, ""

    loc_file = window[start : pos + ext_len]

    # 紧随冒号提取连续数字作为行号，兼容 `File.cpp:123]`、`File.cpp:123 Func` 等多种分隔。
    num_start = pos + ext_len + 1
    num_end = num_start
    win_len = len(window)
    while num_end < win_len and window[num_end].isdigit():
        num_end += 1
    lineno = window[num_start:num_end]
    return loc_file, lineno


# 判断一行是否以 UE 标准时间戳 `[YYYY.MM.DD-HH.MM.SS:mmm]` 开头。
# 参数 line 为已去除行尾换行的单行文本；返回 bool。
def has_ue_timestamp(line):
    return (
        len(line) >= 24
        and line[0] == "["
        and line[5] == "."
        and line[8] == "."
        and line[11] == "-"
    )


# 对单个 UE 日志文件做单遍流式扫描并汇总各类统计指标。
# 参数 path 为可读日志文件路径；返回包含全量统计结果的 dict。
def analyze_log(path):
    total_lines = 0
    ts_lines = 0
    boot_lines = 0
    cont_lines = 0
    err_lines = 0
    opens = 0
    closes = 0
    first_ts = ""
    last_ts = ""
    prev_frame = None
    wraps = 0
    fmax = 0

    cat_counts = Counter()
    cat_err_counts = Counter()
    loc_counts = Counter()
    err_sigs = Counter()
    minute_counts = Counter()

    # 多行块以列表记录 `(续行数, 块头行号, 块头摘要)`，避免同长度块互相覆盖。
    blocks = []
    run = 0
    block_line = 0
    block_hdr = ""
    in_boot = True

    anomaly_count = 0
    anomaly_samples = []

    anomaly_search = ANOMALY_RE.search
    category_match = CATEGORY_RE.match

    # errors="replace" 避免崩溃截断导致的非法 UTF-8 或 NUL 字节中断/跳过扫描；
    # newline=None 统一处理 Windows CRLF 与 Unix LF。
    with open(path, "r", encoding="utf-8", errors="replace", newline=None) as fp:
        for raw_line in fp:
            total_lines += 1
            line = raw_line.rstrip("\r\n")

            if anomaly_search(line):
                anomaly_count += 1
                if len(anomaly_samples) < MAX_ANOMALY_SAMPLES:
                    anomaly_samples.append((total_lines, line[:MAX_ANOMALY_LINE_LEN]))

            is_ts = has_ue_timestamp(line)
            is_open = "Log file open" in line
            is_closed = "Log file closed" in line

            # 统一在进入边界行或新时间戳行前结算前一个多行块。
            if is_open or is_closed:
                if run > MULTILINE_THRESHOLD:
                    blocks.append((run, block_line, block_hdr))
                run = 0
                if is_ts:
                    close_ts = line.find("]", 1)
                    if close_ts > 1:
                        ts = line[1:close_ts]
                        if not first_ts:
                            first_ts = ts
                        last_ts = ts
                        ts_lines += 1
                elif is_open:
                    boot_lines += 1
                if is_open:
                    opens += 1
                    # 多段拼接日志的新起点：重置启动段与帧号基线，避免误判回绕或吞并启动段。
                    in_boot = True
                    prev_frame = None
                if is_closed:
                    closes += 1
                    in_boot = False
                continue

            if not is_ts:
                if in_boot:
                    boot_lines += 1
                else:
                    cont_lines += 1
                    run += 1
                continue

            close_ts = line.find("]", 1)
            if close_ts <= 1:
                if in_boot:
                    boot_lines += 1
                else:
                    cont_lines += 1
                    run += 1
                continue

            if run > MULTILINE_THRESHOLD:
                blocks.append((run, block_line, block_hdr))
            run = 0
            in_boot = False
            ts_lines += 1

            ts = line[1:close_ts]
            if not first_ts:
                first_ts = ts
            last_ts = ts
            # 保留 `MM.DD-HH.MM` 防止跨天长日志的同一时刻合并冲突。
            minute_counts[line[6:17]] += 1

            # 仅当时间戳后紧跟 `[纯数字]` 时解析帧号，避免无帧号行错切正文中的 `]`。
            pos = close_ts + 1
            if pos < len(line) and line[pos] == "[":
                close_frame = line.find("]", pos + 1)
                if close_frame > pos + 1:
                    fstr = line[pos + 1 : close_frame].strip()
                    if fstr.isdigit():
                        frame = int(fstr)
                        if prev_frame is not None and frame < prev_frame:
                            wraps += 1
                        prev_frame = frame
                        if frame > fmax:
                            fmax = frame
                        pos = close_frame + 1

            body = line[pos:]
            colon = body.find(":")
            if 0 < colon <= MAX_CATEGORY_LEN and category_match(body[:colon]):
                catname = body[:colon]
                msg_start = colon + 1
                if msg_start < len(body) and body[msg_start] == " ":
                    msg_start += 1
            else:
                catname = "<无类别>"
                msg_start = 0
            cat_counts[catname] += 1

            # 级别与源定位头均只可能出现在正文前段，先截窗避免在超长行上做无谓切片。
            window = body[msg_start : msg_start + 160]
            lvl = ""
            if window.startswith("Warning: "):
                lvl = "Warning"
            elif window.startswith("Error: "):
                lvl = "Error"
            elif window.startswith("Fatal: "):
                lvl = "Fatal"

            if lvl:
                cat_err_counts[catname] += 1
                err_lines += 1
                sig = normalize_signature(window[len(lvl) + 2 : len(lvl) + 82])
                err_sigs[f"{lvl} | {sig}"] += 1

            loc_file, loc_lineno = extract_source_loc(window)
            if loc_file is not None:
                loc_counts[loc_file] += 1
                head = (
                    f"{catname} | {loc_file}:{loc_lineno}"
                    if loc_lineno
                    else f"{catname} | {loc_file}"
                )
            else:
                head = f"{catname} | {window[:90]}"

            block_line = total_lines
            block_hdr = head

    if run > MULTILINE_THRESHOLD:
        blocks.append((run, block_line, block_hdr))

    return {
        "path": path,
        "total_lines": total_lines,
        "ts_lines": ts_lines,
        "boot_lines": boot_lines,
        "cont_lines": cont_lines,
        "err_lines": err_lines,
        "opens": opens,
        "closes": closes,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "wraps": wraps,
        "fmax": fmax,
        "cat_counts": cat_counts,
        "cat_err_counts": cat_err_counts,
        "loc_counts": loc_counts,
        "err_sigs": err_sigs,
        "blocks": blocks,
        "minute_counts": minute_counts,
        "anomaly_count": anomaly_count,
        "anomaly_samples": anomaly_samples,
    }


# 将 Counter 按频次降序（同频按键降序）格式化为固定宽度榜单行。
# 参数 counter 为计数表，title 为段落标题，top 为最多展示条数；返回文本行列表。
def format_top_section(counter, title, top):
    lines = ["", f"== {title} =="]
    if not counter:
        lines.append("  (无)")
        return lines
    ranked = sorted(counter.items(), key=lambda kv: (kv[1], kv[0]), reverse=True)[:top]
    for key, count in ranked:
        lines.append(f"  {count:09d}\t{key}")
    return lines


# 将类别总行数与报错行数并列展示，用于区分「量大但健康」与「量小但在报错」。
# 参数 cat_counts 为类别总行数，cat_err_counts 为报错行数，title 为标题，top 为上限；返回文本行列表。
def format_category_section(cat_counts, cat_err_counts, title, top):
    lines = ["", f"== {title} =="]
    if not cat_counts:
        lines.append("  (无)")
        return lines
    ranked = sorted(
        cat_counts.items(),
        key=lambda kv: (kv[1], cat_err_counts.get(kv[0], 0), kv[0]),
        reverse=True,
    )[:top]
    for key, count in ranked:
        lines.append(f"  {count:09d}\t{cat_err_counts.get(key, 0):09d}\t{key}")
    return lines


# 将 analyze_log 返回的统计字典渲染为约 60 行的概览文本。
# 参数 stats 为统计结果字典，top 为各榜单条数上限；返回完整输出字符串。
def format_report(stats, top):
    lines = [
        f"== 概览: {stats['path']} ==",
        (
            f"  行数 {stats['total_lines']} | 带时戳 {stats['ts_lines']} "
            f"| 启动段 {stats['boot_lines']} | 续行 {stats['cont_lines']} "
            f"| Warning/Error/Fatal {stats['err_lines']}"
        ),
    ]

    time_line = f"  时间 {stats['first_ts'] or '-'} -> {stats['last_ts'] or '-'}"
    opens = stats["opens"]
    closes = stats["closes"]
    if opens > 1 or closes > 1:
        time_line += f" | Log file open {opens} 次、closed {closes} 次：多段拼接或截断"
    elif closes == 0:
        time_line += " | 没有 Log file closed：日志仍在写入或被截断"
    lines.append(time_line)

    if stats["wraps"] > 0:
        lines.append(
            f"  帧号在 0..{stats['fmax']} 循环，日志内回绕 {stats['wraps']} 次：按帧号过滤必须叠加时间窗"
        )

    lines.extend(
        format_category_section(
            stats["cat_counts"],
            stats["cat_err_counts"],
            "类别直方图  [该类别行数 · 其中 Warning/Error/Fatal · 类别]",
            top,
        )
    )
    lines.extend(format_top_section(stats["loc_counts"], "源文件直方图（日志的定位头）", top))
    lines.extend(format_top_section(stats["err_sigs"], "Warning/Error/Fatal 归一化签名", top))

    lines.extend(["", "== 多行块  [续行数 · 块头行号 · 块头] =="])
    blocks = sorted(stats["blocks"], key=lambda item: (item[0], item[1]), reverse=True)[:top]
    if not blocks:
        lines.append("  (无)")
    else:
        for run, line_no, header in blocks:
            lines.append(f"  {run:06d}\t{line_no:09d}\t{header[:110]}")

    lines.extend(format_top_section(stats["minute_counts"], "每分钟行数（找洪峰时段）", top))

    lines.extend([
        "",
        "== 异常标记（ensure / fatal）==",
        "  同一次 ensure 通常占 3 个标记行（=== Handled ensure / Ensure condition failed / FDebug::EnsureFailed），计数不等于次数",
        f"  标记行数 {stats['anomaly_count']}",
    ])
    for line_no, text in stats["anomaly_samples"]:
        lines.append(f"{line_no}:{text}")

    return "\n".join(lines) + "\n"


# 解析命令行参数，支持 `<logfile> [topN]`。
# 参数 argv 为参数列表（None 时读取 sys.argv[1:]）；返回 Namespace。
def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="生成 UE 日志的单遍规模概览：时序、类别、源定位、错误签名、多行块、帧回绕与异常标记。"
    )
    parser.add_argument("logfile", help="目标 UE 日志文件路径")
    parser.add_argument(
        "top",
        nargs="?",
        type=int,
        default=8,
        help="各直方图与清单最多展示的条数（正整数，默认 8）",
    )
    return parser.parse_args(argv)


# CLI 主入口：校验参数与目标文件可读性，输出概览报告。
# 参数 argv 为可选参数列表；返回进程退出码（0 成功，1 失败）。
def main(argv=None):
    args = parse_args(argv)

    if args.top <= 0:
        print(f"error: topN 必须为正整数，收到: {args.top}", file=sys.stderr)
        return 1

    log_path = args.logfile
    if not os.path.exists(log_path):
        print(f"error: 文件不存在: {log_path}", file=sys.stderr)
        return 1
    if not os.path.isfile(log_path):
        print(f"error: 目标不是普通文件: {log_path}", file=sys.stderr)
        return 1

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    try:
        stats = analyze_log(log_path)
    except OSError as exc:
        print(f"error: 无法读取 {log_path}: {exc}", file=sys.stderr)
        return 1

    sys.stdout.write(format_report(stats, args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
