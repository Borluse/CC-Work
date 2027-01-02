#!/usr/bin/env bash
# 生成 UE 日志的规模概览：时序、类别、源定位、错误签名、多行块、帧回绕。
# 输出约 60 行，用于在取具体内容之前先压规模、确定要深入的方向。
# 用法: pie-log-digest.sh <logfile> [topN]

set -uo pipefail

log=${1:?用法: pie-log-digest.sh <logfile> [topN]}
top=${2:-8}
[[ -r $log ]] || { echo "无法读取: $log" >&2; exit 1; }

# 单遍扫描。字段全靠 index/substr 切，不在整行上跑捕获组正则：百万行级日志上
# gawk 的 match() 会让这类脚本从 1 秒涨到 10 秒以上。
awk -v top="$top" '
function print_top(arr, title,   i, n, list, k) {
  n = 0
  for (k in arr) list[++n] = sprintf("%09d\t%s", arr[k], k)
  printf "\n== %s ==\n", title
  asort(list)
  for (i = n; i > 0 && n - i < top; i--) print "  " list[i]
}

# 类别行数与该类的 Warning/Error 数并列，用来分辨「量大但健康」和「量小但在报错」
function print_top2(arr, extra, title,   i, n, list, k) {
  n = 0
  for (k in arr) list[++n] = sprintf("%09d\t%09d\t%s", arr[k], extra[k] + 0, k)
  printf "\n== %s ==\n", title
  asort(list)
  for (i = n; i > 0 && n - i < top; i--) print "  " list[i]
}

# 行首时间戳形如 [2026.11.20-14.50.41:990]，第 6 位是年份后的点、第 12 位是日期后的横线
substr($0, 1, 1) == "[" && substr($0, 6, 1) == "." && substr($0, 12, 1) == "-" {
  tsline++
  if (index($0, "Log file closed") > 0) { closes++; next }
  a = index($0, "]")            # 时间戳右括号
  ts = substr($0, 2, a - 2)
  if (first == "") first = ts
  last = ts
  minute[substr($0, 13, 5)]++

  rest = substr($0, a + 1)      # [帧号]类别: 正文
  b = index(rest, "]")
  fstr = substr(rest, 2, b - 2)
  gsub(/ /, "", fstr)
  f = fstr + 0
  if (prev != "" && f < prev) wraps++
  prev = f
  if (f > fmax) fmax = f

  body = substr(rest, b + 1)
  c = index(body, ":")
  catname = (c > 1 ? substr(body, 1, c - 1) : body)
  cat[catname]++

  # 级别与定位头都只可能出现在正文前段，先截窗口再判断，避免在超长行上做字符串操作
  w = substr(body, c + 2, 120)
  lvl = ""
  if (substr(w, 1, 9) == "Warning: ") lvl = "Warning"
  else if (substr(w, 1, 7) == "Error: ") lvl = "Error"
  if (lvl != "") {
    caterr[catname]++
    sig = substr(w, length(lvl) + 3, 80)
    gsub(/[0-9a-fA-Fx]{4,}/, "<N>", sig)
    gsub(/[0-9]+/, "<n>", sig)
    errsig[lvl " | " sig]++
    err++
  }

  # 源定位头 [File.cpp:line Func]，前面可能还有一段 (Time/Frame) 前缀
  p = index(w, ".cpp:")
  e = 4                          # 扩展名长度，含点
  if (p == 0) { p = index(w, ".h:"); e = 2 }
  if (p > 0) {
    # 文件名长度受 80 字符窗口限制；向前只扫这一段，避免逐字符回溯拖慢百万行日志
    seg = substr(w, 1, p - 1)
    if (length(seg) > 80) seg = substr(seg, length(seg) - 79)
    sub(/^.*[^A-Za-z0-9_]/, "", seg)
    locfile = seg substr(w, p, e)
    loc[locfile]++
    sp = index(substr(w, p + e + 1), " ")
    lineno = (sp > 0 ? substr(w, p + e + 1, sp - 1) : "")
    head = catname " | " locfile (lineno != "" ? ":" lineno : "")
  } else head = catname " | " substr(w, 1, 90)

  if (run > 50) { blocks[run] = blockline; blocklabel[run] = hdr }
  run = 0
  hdr = head
  blockline = NR
  next
}

{
  cont++
  if (index($0, "Log file open") > 0) { opens++; next }
  if (tsline) run++        # 首个时戳行之前的属于启动段
  else boot++
}

END {
  if (run > 50) { blocks[run] = blockline; blocklabel[run] = hdr }
  printf "== 概览: %s ==\n", FILENAME
  printf "  行数 %d | 带时戳 %d | 启动段 %d | 续行 %d | Warning/Error %d\n", NR, tsline, boot, cont - boot, err
  printf "  时间 %s -> %s", first, last
  if (opens > 1 || closes > 1) printf " | Log file open %d 次、closed %d 次：多段拼接或截断", opens, closes
  else if (closes == 0) printf " | 没有 Log file closed：日志仍在写入或被截断"
  printf "\n"
  if (wraps > 0) printf "  帧号在 0..%d 循环，日志内回绕 %d 次：按帧号过滤必须叠加时间窗\n", fmax, wraps

  print_top2(cat, caterr, "类别直方图  [该类别行数 · 其中 Warning+Error · 类别]")
  print_top(loc, "源文件直方图（日志的定位头）")
  print_top(errsig, "Warning/Error 归一化签名")

  printf "\n== 多行块  [续行数 · 块头行号 · 块头] ==\n"
  n = 0
  for (k in blocks) bl[++n] = sprintf("%06d\t%09d\t%s", k, blocks[k], substr(blocklabel[k], 1, 110))
  asort(bl)
  for (i = n; i > 0 && n - i < top; i--) print "  " bl[i]

  print_top(minute, "每分钟行数（找洪峰时段）")
}' "$log"

echo
echo "== 异常标记（ensure / fatal）=="
echo "  同一次 ensure 占 3 个标记行（=== Handled ensure / Ensure condition failed / FDebug::EnsureFailed），计数不等于次数"
rg -c '=== Handled ensure|Ensure condition failed|FDebug::EnsureFailed|LowLevelFatalError|Fatal error|Access violation|Assertion failed|=== Critical error|LogAssert|Check failed' "$log" 2>/dev/null | sed 's/^/  标记行数 /' || echo "  标记行数 0"
rg -n -m 15 '=== Handled ensure|Ensure condition failed|FDebug::EnsureFailed|LowLevelFatalError|Fatal error|Access violation|Assertion failed|=== Critical error|LogAssert|Check failed' "$log" 2>/dev/null | cut -c1-170 || true
