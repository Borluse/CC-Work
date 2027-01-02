"""story_rsi.py 的行为测试：在临时工作区上验证统一 3 态账本规则与命令输出。

运行：python -m unittest test_story_rsi（在本目录下）。
"""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

import story_rsi


class StoryRsiTestCase(unittest.TestCase):
    """每个用例使用独立的临时工作区，并提供命令执行与账本读取辅助。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        # 写命令要求 .agent 已存在；缺失场景由 AgentDirGuardTests 单独构造。
        (self.root / ".agent").mkdir()

    def run_cmd(self, *argv):
        """执行命令，返回 (退出码, stdout, stderr)。"""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = story_rsi.main(["--cwd", str(self.root), *argv])
            except SystemExit as exit_request:  # 用法错误由解析器直接退出
                code = exit_request.code
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv):
        """执行命令并断言成功，返回 stdout。"""
        code, out, err = self.run_cmd(*argv)
        self.assertEqual(code, 0, err)
        return out

    def fail(self, *argv):
        """执行命令并断言以退出码 1 失败，返回 stderr。"""
        code, _, err = self.run_cmd(*argv)
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("error: "), err)
        return err

    def path(self, relative):
        return self.root / relative

    def text(self, relative):
        return self.path(relative).read_text(encoding="utf-8")

    def doc(self, relative):
        return yaml.safe_load(self.text(relative))

    def setup_milestone(self, name="切片1"):
        self.ok("milestone", "create", name)

    def ledger_path(self, slug="主题A"):
        return f".agent/story/{slug}/index.yaml"

    def write(self, relative, content):
        """直接写入原始文本，用于构造手写或损坏的账本。"""
        target = self.path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


class MilestoneTests(StoryRsiTestCase):
    def test_create_writes_date_unquoted_and_switches_current(self):
        self.setup_milestone("切片1")
        self.ok("milestone", "create", "切片2")
        text = self.text(".agent/milestones.yaml")
        self.assertIn("current: 切片2", text)
        self.assertRegex(text, r"created: \d{4}-\d{2}-\d{2}\n")
        self.assertNotIn("'", text)

    def test_no_switch_keeps_current(self):
        self.setup_milestone("切片1")
        self.ok("milestone", "create", "切片2", "--no-switch")
        self.assertEqual(self.doc(".agent/milestones.yaml")["current"], "切片1")

    def test_use_and_errors(self):
        self.setup_milestone("切片1")
        self.ok("milestone", "create", "切片2")
        self.ok("milestone", "use", "切片1")
        self.assertEqual(self.doc(".agent/milestones.yaml")["current"], "切片1")
        self.fail("milestone", "use", "不存在")
        self.fail("milestone", "create", "切片1")
        self.fail("milestone", "create", "a/b")


class NextIdTests(StoryRsiTestCase):
    def test_requirement_ids_are_sequential_default_in_progress(self):
        self.setup_milestone()
        self.assertEqual(self.ok("next-id", "主题A", "requirement", "第一").strip(), "requirement 1 主题A 进行中")
        self.ok("next-id", "主题A", "requirement", "第二", "--file", "切片1/需求2_第二.md")
        data = self.doc(self.ledger_path())
        self.assertEqual(data["requirement"], 2)
        self.assertEqual(data["bug"], 0)
        self.assertNotIn("bugs", data)
        self.assertEqual(list(data["items"][0]), ["id", "title", "milestone", "status"])
        self.assertEqual(data["items"][1]["file"], "切片1/需求2_第二.md")
        self.assertNotIn("null", self.text(self.ledger_path()))
        self.assertIn("\n  - id: 1", self.text(self.ledger_path()))

    def test_counter_wins_over_directory_contents(self):
        self.setup_milestone()
        (self.root / ".agent/story/主题A/切片1").mkdir(parents=True)
        (self.root / ".agent/story/主题A/切片1/需求9_历史.md").write_text("x", encoding="utf-8")
        self.ok("next-id", "主题A", "requirement", "新")
        self.assertEqual(self.doc(self.ledger_path())["items"][0]["id"], 1)

    def test_bug_req_and_unified_default_status(self):
        self.setup_milestone()
        self.ok("next-id", "主题A", "bug", "有关联", "--req", "3")
        self.ok("next-id", "主题A", "bug", "无关联")
        bugs = self.doc(self.ledger_path())["bugs"]
        self.assertEqual(bugs[0]["req"], 3)
        self.assertNotIn("req", bugs[1])
        self.assertEqual(bugs[0]["status"], "进行中")
        self.assertEqual(list(bugs[0]), ["id", "title", "req", "milestone", "status"])

    def test_file_id_placeholder_is_replaced_and_printed(self):
        self.setup_milestone()
        out = self.ok("next-id", "主题A", "requirement", "标题", "--file", "切片1/需求{id}_标题.md")
        self.assertEqual(out.strip(), "requirement 1 主题A 进行中 切片1/需求1_标题.md")
        out = self.ok("next-id", "主题A", "bug", "缺陷", "--file", "切片1/bug/Bug{id}_缺陷.md")
        self.assertEqual(out.strip(), "bug 1 主题A 进行中 切片1/bug/Bug1_缺陷.md")
        data = self.doc(self.ledger_path())
        self.assertEqual(data["items"][0]["file"], "切片1/需求1_标题.md")
        self.assertEqual(data["bugs"][0]["file"], "切片1/bug/Bug1_缺陷.md")
        self.ok("next-id", "主题A", "requirement", "第二", "--file", "切片1/需求{id}_第二.md")
        self.assertEqual(self.doc(self.ledger_path())["items"][1]["file"], "切片1/需求2_第二.md")

    def test_errors_leave_files_untouched(self):
        self.fail("next-id", "主题A", "requirement", "无 milestone")
        self.assertFalse(self.path(".agent/story").exists())
        self.setup_milestone()
        self.fail("next-id", "quick", "requirement", "保留名")
        self.fail("next-id", "主题A", "requirement", "旧过程态", "--status", "待设计")
        self.fail("next-id", "主题A", "requirement", "带 req", "--req", "1")
        self.assertFalse(self.path(self.ledger_path()).exists())


class SetStatusTests(StoryRsiTestCase):
    def setUp(self):
        super().setUp()
        self.setup_milestone()
        self.ok("next-id", "主题A", "requirement", "需求一")
        self.ok("next-id", "主题A", "bug", "缺陷一")

    def entry(self, kind="items"):
        return self.doc(self.ledger_path())[kind][0]

    def set(self, *extra):
        return self.ok("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1", *extra)

    def test_status_transitions_without_prior_stack(self):
        self.assertEqual(self.set("--status", "阻塞").strip(), "主题A/1 阻塞")
        self.assertNotIn("prior_status", self.entry())
        self.assertEqual(self.set("--status", "进行中").strip(), "主题A/1 进行中")
        self.assertEqual(self.set("--status", "已完成").strip(), "主题A/1 已完成")

    def test_legacy_process_statuses_and_restore_flag_are_rejected(self):
        for old in ("待设计", "设计中", "已确认", "实现中", "已Review"):
            self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1", "--status", old)
        self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1", "--restore")

    def test_keywords_replace_and_clear_keep_status(self):
        self.set("--status", "阻塞")
        self.set("--keywords", "story_rsi.py, 账本脚本，story_rsi.py")
        self.assertEqual(self.entry()["keywords"], ["story_rsi.py", "账本脚本"])
        self.assertEqual(self.entry()["status"], "阻塞")
        self.assertEqual(list(self.entry()), ["id", "title", "milestone", "status", "keywords"])
        self.set("--keywords", "")
        self.assertNotIn("keywords", self.entry())

    def test_review_paths_written_and_cleared(self):
        self.set("--review-kind", "code", "--review-path", "切片1/review/需求1_代码review.md")
        self.assertEqual(self.entry()["code_review"], "切片1/review/需求1_代码review.md")
        self.set("--clear-review")
        self.assertNotIn("code_review", self.entry())
        self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1", "--review-kind", "code")

    def test_bug_shares_unified_statuses_and_field_restrictions(self):
        self.ok("set-status", "--kind", "bug", "--slug", "主题A", "--id", "1", "--status", "阻塞")
        self.assertEqual(self.entry("bugs")["status"], "阻塞")
        self.ok("set-status", "--kind", "bug", "--slug", "主题A", "--id", "1", "--status", "已完成")
        self.assertEqual(self.entry("bugs")["status"], "已完成")
        self.fail("set-status", "--kind", "bug", "--slug", "主题A", "--id", "1", "--status", "已修复")
        self.fail("set-status", "--kind", "bug", "--slug", "主题A", "--id", "1", "--keywords", "a")

    def test_argument_validation(self):
        self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1")
        self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "9", "--status", "已完成")

    def test_unknown_keys_and_legacy_prior_status_dropped_on_write(self):
        path = self.path(self.ledger_path())
        data = self.doc(self.ledger_path())
        data["items"][0].update({"continues": [2], "prior_status": ["实现中"], "extra": "x"})
        path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        self.set("--status", "已完成")
        entry = self.entry()
        self.assertEqual(entry["continues"], [2])
        self.assertNotIn("prior_status", entry)
        self.assertNotIn("extra", entry)


class QuickTests(StoryRsiTestCase):
    def test_quick_uses_unified_statuses(self):
        self.setup_milestone()
        quick = self.path(".agent/story/quick/切片1/index.yaml")
        quick.parent.mkdir(parents=True)
        quick.write_text("items:\n  - title: 修日志\n    status: 进行中\n", encoding="utf-8")
        self.ok("set-status", "--kind", "quick", "--title", "修日志", "--status", "阻塞")
        self.ok("set-status", "--kind", "quick", "--title", "修日志", "--status", "已完成")
        self.assertEqual(self.doc(".agent/story/quick/切片1/index.yaml"), {"items": [{"title": "修日志", "status": "已完成"}]})
        self.fail("set-status", "--kind", "quick", "--title", "不存在", "--status", "已完成")
        self.fail("set-status", "--kind", "quick", "--title", "修日志", "--status", "已确认")


class QuickCreateTests(StoryRsiTestCase):
    QUICK = ".agent/story/quick/切片1/index.yaml"

    def setUp(self):
        super().setUp()
        self.setup_milestone()

    def create(self, *extra):
        return self.ok("set-status", "--kind", "quick", "--title", "新任务", "--create", *extra)

    def test_create_defaults_to_in_progress(self):
        self.assertEqual(self.create().strip(), "quick 新任务 进行中")
        self.ok("set-status", "--kind", "quick", "--title", "第二个", "--create", "--status", "阻塞")
        self.assertEqual(self.doc(self.QUICK), {"items": [
            {"title": "新任务", "status": "进行中"}, {"title": "第二个", "status": "阻塞"}]})
        self.assertIn("quick 切片1: 新任务, 第二个", self.ok("init"))

    def test_create_errors_leave_file_untouched(self):
        self.create()
        before = self.text(self.QUICK)
        self.fail("set-status", "--kind", "quick", "--title", "新任务", "--create")
        self.fail("set-status", "--kind", "quick", "--title", "别的", "--create", "--status", "待确认")
        self.fail("set-status", "--kind", "quick", "--title", "新任务")  # 更新已有条目必须给 --status
        self.fail("set-status", "--kind", "quick", "--title", "别的", "--create", "--keywords", "a")
        self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1", "--create")
        self.assertEqual(self.text(self.QUICK), before)


class InitDetailsTests(StoryRsiTestCase):
    def test_init_slug_lists_all_populated_fields(self):
        self.setup_milestone()
        self.ok("next-id", "主题A", "requirement", "有文档", "--file", "切片1/需求{id}_有文档.md")
        self.ok("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1", "--keywords", "词一,词二",
                "--review-kind", "code", "--review-path", "切片1/review/r.md")
        self.ok("next-id", "主题A", "requirement", "无文档")
        self.ok("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "2", "--status", "阻塞")
        self.ok("next-id", "主题A", "bug", "缺陷", "--req", "1", "--file", "切片1/bug/Bug{id}_缺陷.md")
        data = self.doc(self.ledger_path())
        data["items"][0]["continued_by"] = [2]
        data["items"][1]["continues"] = [1]
        self.write(self.ledger_path(), yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
        lines = self.ok("init", "主题A").splitlines()
        self.assertIn(
            "1 有文档 进行中 milestone=切片1 file=切片1/需求1_有文档.md keywords=词一,词二 continued_by=2 code_review=切片1/review/r.md",
            lines,
        )
        self.assertIn("2 无文档 阻塞 milestone=切片1 continues=1", lines)
        self.assertIn("bug1 缺陷 进行中 milestone=切片1 req=1 file=切片1/bug/Bug1_缺陷.md", lines)


class AgentDirGuardTests(StoryRsiTestCase):
    def setUp(self):
        super().setUp()
        self.path(".agent").rmdir()

    def test_write_commands_refuse_to_create_agent_dir(self):
        for argv in (
            ("milestone", "create", "切片1"),
            ("next-id", "主题A", "requirement", "标题", "--milestone", "切片1"),
            ("set-status", "--kind", "quick", "--title", "t", "--create", "--milestone", "切片1"),
        ):
            self.assertIn(".agent 不存在", self.fail(*argv))
        self.assertFalse(self.path(".agent").exists())

    def test_read_commands_still_work(self):
        self.assertIn("agent no", self.ok("init"))
        self.assertEqual(self.ok("status").strip(), "无条目")
        self.assertEqual(self.ok("search", "任意词").strip(), "无命中")


class ReadOnlyCommandTests(StoryRsiTestCase):
    def setUp(self):
        super().setUp()
        self.setup_milestone()
        self.ok("next-id", "缓存优化", "requirement", "磁盘缓存策略", "--file", "切片1/需求1_磁盘缓存策略.md")
        self.ok("set-status", "--kind", "requirement", "--slug", "缓存优化", "--id", "1", "--keywords", "磁盘缓存,LRU")
        self.ok("next-id", "登录改造", "requirement", "登录流程")
        self.ok("set-status", "--kind", "requirement", "--slug", "登录改造", "--id", "1", "--status", "阻塞")

    def test_search_ranks_and_filters_generic_terms(self):
        out = self.ok("search", "LRU").strip().splitlines()
        self.assertEqual(out, ["缓存优化/1 磁盘缓存策略 [进行中·切片1] 切片1/需求1_磁盘缓存策略.md"])
        self.assertEqual(self.ok("search", "不存在的词").strip(), "无命中")
        self.fail("search", "设计", "x")

    def test_search_ignores_quick_directory(self):
        quick = self.path(".agent/story/quick/切片1/index.yaml")
        quick.parent.mkdir(parents=True)
        quick.write_text("items:\n  - title: 缓存清理\n    status: 进行中\n", encoding="utf-8")
        self.assertNotIn("quick", self.ok("search", "缓存清理"))

    def test_status_groups_cleanly(self):
        out = self.ok("status")
        self.assertIn("进行中 1\n  缓存优化/1 磁盘缓存策略\n", out)
        self.assertIn("阻塞 1\n  登录改造/1 登录流程\n", out)

    def test_status_quick_and_missing_current(self):
        self.assertEqual(self.ok("status", "--kind", "quick").strip(), "无条目")
        self.fail("status", "--kind", "quick", "--milestone", "../bad")
        (self.root / ".agent/milestones.yaml").unlink()
        self.fail("status", "--kind", "quick")
        out = self.ok("status", "--kind", "all")
        self.assertIn("缓存优化/1 磁盘缓存策略", out)
        self.assertIn("! 跳过 Quick 汇总", out)

    def test_init_reports_environment_and_topic(self):
        out = self.ok("init", "缓存优化")
        self.assertIn("agent yes", out)
        self.assertIn("current 切片1", out)
        self.assertIn("topics 登录改造 缓存优化", out)
        self.assertIn("topic 缓存优化 root=.agent/story/缓存优化 ledger=.agent/story/缓存优化/index.yaml dir=.agent/story/缓存优化/切片1", out)
        self.assertIn("1 磁盘缓存策略 进行中", out)

    def test_init_warnings(self):
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        self.root = Path(empty.name)
        self.assertIn("! 工作目录下没有 .agent", self.ok("init"))
        (self.root / ".agent").mkdir()
        self.assertIn("! 缺少 .agent/milestones.yaml", self.ok("init"))
        self.setup_milestone()
        self.assertIn("! 没有正式主题 不存在", self.ok("init", "不存在"))
        self.write(".agent/milestones.yaml", "current: ../bad\nmilestones:\n  切片1:\n    created: 2026-08-05\n")
        out = self.ok("init")
        self.assertIn("必须是单个非空路径段", out)
        self.assertIn("不在 milestones 中", out)


class SearchRankingTests(StoryRsiTestCase):
    def setUp(self):
        super().setUp()
        self.setup_milestone()
        self.ok("next-id", "主题B", "requirement", "缓存")  # 标题全等 + keywords 精确
        self.ok("set-status", "--kind", "requirement", "--slug", "主题B", "--id", "1", "--keywords", "缓存")
        self.ok("next-id", "主题B", "requirement", "磁盘缓存清理")  # 仅标题包含
        self.ok("next-id", "主题B", "requirement", "缓存扩容")  # 仅标题包含，与上一条同分
        self.ok("set-status", "--kind", "requirement", "--slug", "主题B", "--id", "2", "--status", "已完成")

    def labels(self, *argv):
        return [line.split(" ")[0] for line in self.ok("search", *argv).splitlines() if not line.startswith("!")]

    def test_score_then_slug_and_id_order(self):
        self.assertEqual(self.labels("缓存"), ["主题B/1", "主题B/2", "主题B/3"])

    def test_limit_truncates_with_notice(self):
        out = self.ok("search", "缓存", "--limit", "2")
        self.assertEqual(len(out.splitlines()), 3)
        self.assertIn("! 共 3 条命中，仅显示前 2 条", out)
        self.fail("search", "缓存", "--limit", "0")

    def test_status_and_slug_filters(self):
        self.assertEqual(self.labels("缓存", "--status", "已完成"), ["主题B/2"])
        self.assertEqual(self.ok("search", "缓存", "--slug", "主题C").strip(), "无命中")


class SearchBugTests(StoryRsiTestCase):
    def setUp(self):
        super().setUp()
        self.setup_milestone()
        self.ok("next-id", "主题D", "requirement", "登录崩溃修复")
        self.ok("next-id", "主题D", "bug", "登录崩溃", "--req", "1", "--file", "切片1/bug/Bug{id}_登录崩溃.md")
        self.ok("next-id", "主题D", "bug", "支付超时")

    def test_bug_hit_uses_bug_label_and_sorts_after_requirement_on_tie(self):
        lines = self.ok("search", "登录崩溃").splitlines()
        self.assertEqual([line.split(" ")[0] for line in lines], ["主题D/1", "主题D/bug1"])
        self.assertEqual(lines[1], "主题D/bug1 登录崩溃 [进行中·切片1] 切片1/bug/Bug1_登录崩溃.md")

    def test_bug_without_file_and_status_filter(self):
        self.assertEqual(self.ok("search", "支付超时").strip(), "主题D/bug2 支付超时 [进行中·切片1] -")
        self.ok("set-status", "--kind", "bug", "--slug", "主题D", "--id", "2", "--status", "已完成")
        self.assertEqual(self.ok("search", "支付超时", "--status", "进行中").strip(), "无命中")
        self.assertIn("主题D/bug2", self.ok("search", "支付超时", "--status", "已完成"))


class LedgerConsistencyTests(StoryRsiTestCase):
    def test_counter_below_max_id_is_rejected_and_file_untouched(self):
        self.setup_milestone()
        self.write(".agent/story/主题A/index.yaml",
                   "requirement: 1\nbug: 0\nitems:\n"
                   "  - {id: 1, title: a, milestone: 切片1, status: 进行中}\n"
                   "  - {id: 2, title: b, milestone: 切片1, status: 进行中}\n")
        before = self.text(".agent/story/主题A/index.yaml")
        self.assertIn("计数器（1）小于已有最大编号（2）", self.fail("next-id", "主题A", "requirement", "c"))
        self.assertEqual(self.text(".agent/story/主题A/index.yaml"), before)

    def test_bug_counter_and_duplicate_ids_are_rejected(self):
        self.setup_milestone()
        self.write(".agent/story/主题A/index.yaml",
                   "requirement: 0\nbug: 0\nbugs:\n  - {id: 1, title: x, milestone: 切片1, status: 进行中}\n")
        self.assertIn("bug 计数器（0）小于已有最大编号（1）", self.fail("status"))
        self.write(".agent/story/主题A/index.yaml",
                   "requirement: 2\nbug: 0\nitems:\n"
                   "  - {id: 1, title: a, milestone: 切片1, status: 进行中}\n"
                   "  - {id: 1, title: b, milestone: 切片1, status: 进行中}\n")
        self.assertIn("id 有重复", self.fail("status"))

    def test_legacy_key_is_rejected_with_hint(self):
        self.setup_milestone()
        self.write(".agent/story/主题A/index.yaml",
                   "需求: 1\nbug: 0\nitems:\n  - {id: 1, title: a, milestone: 切片1, status: 进行中}\n")
        self.assertIn("旧键 需求", self.fail("next-id", "主题A", "requirement", "c"))


class WriteFormatTests(StoryRsiTestCase):
    def test_long_title_with_spaces_is_not_folded(self):
        self.setup_milestone()
        title = " ".join(["long"] * 40)
        self.ok("next-id", "主题A", "requirement", title)
        self.assertIn(f"title: {title}\n", self.text(self.ledger_path()))
        self.assertEqual(self.doc(self.ledger_path())["items"][0]["title"], title)

    def test_backslashes_in_paths_are_normalized(self):
        self.setup_milestone()
        self.ok("next-id", "主题A", "requirement", "标题", "--file", "切片1\\需求{id}_标题.md")
        self.ok("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1",
                "--review-kind", "design", "--review-path", "切片1\\review\\r.md")
        entry = self.doc(self.ledger_path())["items"][0]
        self.assertEqual(entry["file"], "切片1/需求1_标题.md")
        self.assertEqual(entry["design_review"], "切片1/review/r.md")


class LedgerValidationTests(StoryRsiTestCase):
    """损坏账本必须走 `error:` 通道，并且不改动任何文件。"""

    HEADER = "requirement: 1\nbug: 0\n"

    def ledger(self, body, header=HEADER):
        self.write(self.ledger_path(), header + body)
        return self.text(self.ledger_path())

    def test_non_string_title_is_rejected_on_search(self):
        self.setup_milestone()
        self.ledger("items:\n  - id: 1\n    title: true\n    milestone: 切片1\n    status: 进行中\n")
        self.assertIn("title 必须是字符串", self.fail("search", "true"))

    def test_missing_id_is_rejected_and_file_untouched(self):
        self.setup_milestone()
        before = self.ledger("items:\n  - title: 无id\n    milestone: 切片1\n    status: 进行中\n")
        self.assertIn("缺少整数 id", self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1", "--status", "已完成"))
        self.assertEqual(self.text(self.ledger_path()), before)

    def test_boolean_counter_is_not_treated_as_one(self):
        self.setup_milestone()
        before = self.ledger("", header="requirement: true\nbug: 0\n")
        self.assertIn("requirement 必须是非负整数", self.fail("next-id", "主题A", "requirement", "标题"))
        self.assertEqual(self.text(self.ledger_path()), before)

    def test_negative_counter_and_structure_errors(self):
        self.setup_milestone()
        self.ledger("", header="requirement: -1\nbug: 0\n")
        self.fail("status")
        self.ledger("items: {a: 1}\n")
        self.fail("status")
        self.ledger("- 1\n- 2\n", header="")
        self.fail("status")

    def test_invalid_quick_ledger(self):
        self.setup_milestone()
        self.write(".agent/story/quick/切片1/index.yaml", "items:\n  - title: 缺状态\n")
        self.fail("status", "--kind", "quick")

    def test_invalid_fields_block_status_and_keyword_updates(self):
        path = self.path(self.ledger_path())
        for field, value in (("title", "  "), ("milestone", ""), ("status", " "),
                             ("file", 123), ("design_review", False), ("code_review", []),
                             ("continues", ["abc"]), ("continued_by", [True]), ("keywords", [1]),
                             ("keywords", [" "])):
            with self.subTest(field=field, value=value):
                entry = {"id": 1, "title": "标题", "milestone": "切片1", "status": "进行中"}
                entry[field] = value
                self.ledger(yaml.safe_dump({"items": [entry]}, allow_unicode=True))
                before = path.read_bytes()
                self.assertIn(field, self.fail("status"))
                error = self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1",
                                  "--keywords", "新关键词")
                self.assertIn(field, error)
                self.assertEqual(path.read_bytes(), before)

    # 旧版故事账本中的过程状态（如 设计中、已Review）和 prior_status 不阻塞读写：
    # 未触碰的历史条目保留原状并告警；更新目标条目时校验新状态并清理其未定义字段。
    def test_legacy_status_and_prior_status_compatible_with_reads_and_writes(self):
        self.setup_milestone()
        entry = {"id": 1, "title": "旧账本", "milestone": "切片1", "status": "设计中", "prior_status": ["待设计"]}
        self.ledger(yaml.safe_dump({"items": [entry]}, allow_unicode=True))
        for argv in (("status",), ("search", "旧账本"), ("init", "主题A")):
            out = self.ok(*argv)
            self.assertIn("设计中", out)
            self.assertIn("不在枚举内", out)
            self.assertIn("未定义字段 prior_status", out)
        # 追加新需求不阻断，且保留未触碰旧条目的状态与 prior_status。
        out = self.ok("next-id", "主题A", "requirement", "新需求")
        self.assertIn("requirement 2 主题A 进行中", out)
        self.assertIn("不在枚举内", out)
        items = self.doc(self.ledger_path())["items"]
        self.assertEqual(items[0]["status"], "设计中")
        self.assertEqual(items[0]["prior_status"], ["待设计"])
        self.assertEqual(items[1]["status"], "进行中")
        # 更新新条目也不破坏旧条目，但目标新状态仍受枚举校验。
        self.fail("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "2", "--status", "已Review")
        self.ok("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "2", "--status", "已完成")
        self.assertEqual(self.doc(self.ledger_path())["items"][0]["prior_status"], ["待设计"])
        # 显式更新旧条目本身时，置为合法状态并丢弃其未定义字段 prior_status。
        self.ok("set-status", "--kind", "requirement", "--slug", "主题A", "--id", "1", "--status", "已完成")
        updated = self.doc(self.ledger_path())["items"][0]
        self.assertEqual(updated["status"], "已完成")
        self.assertNotIn("prior_status", updated)

    def test_invalid_bug_fields_block_allocation(self):
        self.setup_milestone()
        for field, value in (("req", True), ("req", "1")):
            with self.subTest(field=field, value=value):
                bug = {"id": 1, "title": "缺陷", "milestone": "切片1", "status": "进行中"}
                bug[field] = value
                before = self.ledger(yaml.safe_dump({"bug": 1, "bugs": [bug]}, allow_unicode=True), header="")
                self.assertIn(field, self.fail("next-id", "主题A", "bug", "另一个缺陷"))
                self.assertEqual(self.text(self.ledger_path()), before)

    def test_legacy_bug_status_does_not_block_new_bug_allocation(self):
        self.setup_milestone()
        bug = {"id": 1, "title": "旧缺陷", "milestone": "切片1", "status": "已修复"}
        self.ledger(yaml.safe_dump({"bug": 1, "bugs": [bug]}, allow_unicode=True), header="")
        out = self.ok("next-id", "主题A", "bug", "新缺陷")
        self.assertIn("bug 2 主题A 进行中", out)
        self.assertIn("不在枚举内", out)
        bugs = self.doc(self.ledger_path())["bugs"]
        self.assertEqual(bugs[0]["status"], "已修复")
        self.assertEqual(bugs[1]["status"], "进行中")
        self.fail("next-id", "主题A", "bug", "非法状态", "--status", "已修复")

    def test_unknown_keys_warn_on_read(self):
        self.setup_milestone()
        entry = {"id": 1, "title": "拼错字段", "milestone": "切片1", "status": "进行中", "continue": [2]}
        self.ledger(yaml.safe_dump({"items": [entry]}, allow_unicode=True))
        out = self.ok("status")
        self.assertIn("拼错字段", out)
        self.assertIn("未定义字段 continue", out)

    def test_invalid_quick_fields_block_creation(self):
        self.setup_milestone()
        path = ".agent/story/quick/切片1/index.yaml"
        self.write(path, yaml.safe_dump({"items": [{"title": " ", "status": "进行中"}]}))
        before = self.path(path).read_bytes()
        self.fail("status", "--kind", "quick")
        self.fail("set-status", "--kind", "quick", "--title", "新任务", "--create")
        self.assertEqual(self.path(path).read_bytes(), before)

    def test_quick_legacy_status_compatible_with_reads_and_creation(self):
        self.setup_milestone()
        path = ".agent/story/quick/切片1/index.yaml"
        self.write(path, yaml.safe_dump({"items": [{"title": "任务", "status": "待确认"}]}))
        out = self.ok("status", "--kind", "quick")
        self.assertIn("任务", out)
        self.assertIn("不在枚举内", out)
        created = self.ok("set-status", "--kind", "quick", "--title", "新任务", "--create")
        self.assertIn("quick 新任务 进行中", created)
        self.assertIn("不在枚举内", created)
        self.assertEqual(self.doc(path)["items"], [
            {"title": "任务", "status": "待确认"},
            {"title": "新任务", "status": "进行中"},
        ])
        self.fail("set-status", "--kind", "quick", "--title", "非法任务", "--create", "--status", "待确认")

    def test_empty_ledger_file_is_a_valid_empty_ledger(self):
        self.setup_milestone()
        self.write(self.ledger_path(), "")
        self.assertEqual(self.ok("next-id", "主题A", "requirement", "首条").strip(), "requirement 1 主题A 进行中")


class MilestoneValidationTests(StoryRsiTestCase):
    def milestones(self, created):
        self.write(".agent/milestones.yaml", f"current: 切片1\nmilestones:\n  切片1:\n    created: {created}\n")
        return self.text(".agent/milestones.yaml")

    def test_invalid_created_blocks_write_but_not_diagnosis(self):
        before = self.milestones("not-a-date")
        self.assertIn("created 缺失或不是 YYYY-MM-DD", self.fail("milestone", "create", "切片2"))
        self.assertEqual(self.text(".agent/milestones.yaml"), before)
        self.assertIn("current 切片1", self.ok("init"))

    def test_missing_created_is_rejected_on_write(self):
        self.write(".agent/milestones.yaml", "current: 切片1\nmilestones:\n  切片1: {}\n")
        self.fail("milestone", "use", "切片1")
        self.assertNotIn("null", self.text(".agent/milestones.yaml"))

    def test_timestamp_is_normalized_to_date(self):
        self.milestones("2026-01-01T12:00:00")
        self.ok("milestone", "create", "切片2")
        text = self.text(".agent/milestones.yaml")
        self.assertIn("created: 2026-01-01\n", text)
        self.assertNotIn("12:00", text)

    def test_milestones_must_be_mapping(self):
        self.write(".agent/milestones.yaml", "current: 切片1\nmilestones: [a, b]\n")
        self.fail("milestone", "create", "切片2")


class IoAndUsageTests(StoryRsiTestCase):
    def test_read_failure_uses_error_channel(self):
        self.setup_milestone()
        self.ok("next-id", "主题A", "requirement", "标题")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("locked")):
            self.assertIn("无法读取", self.fail("status"))

    def test_replace_failure_cleans_temp_file(self):
        self.setup_milestone()
        with mock.patch.object(story_rsi.os, "replace", side_effect=PermissionError("locked")):
            self.assertIn("无法写入", self.fail("next-id", "主题A", "requirement", "标题"))
        self.assertEqual(list(self.root.rglob("*.tmp")), [])
        self.assertFalse(self.path(self.ledger_path()).exists())

    def test_usage_errors_exit_with_one_and_error_prefix(self):
        self.fail()
        self.fail("search")
        self.fail("milestone", "rename", "x")
        self.fail("next-id", "主题A", "requirement", "标题", "--req", "abc")


class ReservedNameTests(StoryRsiTestCase):
    def test_windows_reserved_names_are_rejected(self):
        self.setup_milestone()
        for name in ("CON", "nul", "COM1", "lpt9.txt"):
            self.assertIn("保留名", self.fail("next-id", name, "requirement", "标题"))
            self.assertIn("保留名", self.fail("milestone", "create", name))
        self.assertFalse(self.path(".agent/story").exists())

    def test_similar_names_are_allowed(self):
        self.setup_milestone()
        self.ok("next-id", "CONSOLE", "requirement", "标题")
        self.ok("milestone", "create", "COM10")


class FindTests(StoryRsiTestCase):
    """正文检索：定位、权重、过滤与容错。"""

    def test_reports_relative_path_heading_and_line(self):
        self.write(".agent/story/怪物技能/总览.md", "# 顶层\n\n## 共同约束\n禁用 ApplyRootMotionConstantForce\n")
        out = self.ok("find", "ApplyRootMotionConstantForce")
        self.assertIn("story/怪物技能/总览.md 1", out)
        self.assertIn("顶层 › 共同约束 4: 禁用 ApplyRootMotionConstantForce", out)

    def test_heading_hit_outranks_body_hit(self):
        self.write(".agent/story/主题A/正文.md", "# 其他\n环绕飞行在正文里\n")
        self.write(".agent/story/主题A/标题.md", "# 环绕飞行\n无关内容\n")
        out = self.ok("find", "环绕飞行")
        self.assertLess(out.index("标题.md"), out.index("正文.md"))

    def test_hits_and_limit_truncate_with_warning(self):
        for index in range(3):
            self.write(f".agent/story/主题A/f{index}.md", "# 标题\n环绕飞行\n环绕飞行\n")
        out = self.ok("find", "环绕飞行", "--limit", "2", "--hits", "1")
        self.assertEqual(out.count(": 环绕飞行\n"), 2)
        self.assertIn("! 共 3 个文件命中，仅显示前 2 个", out)

    def test_no_hit_empty_tokens_and_generic_words_allowed(self):
        self.write(".agent/story/主题A/a.md", "# 标题\nreview 与 quick 说明\n")
        self.assertEqual(self.ok("find", "不存在的词").strip(), "无命中")
        self.assertIn("没有有效词元", self.fail("find", "a"))
        self.assertIn("story/主题A/a.md", self.ok("find", "review"))
        self.assertIn("story/主题A/a.md", self.ok("find", "quick"))

    def test_requires_agent_directory(self):
        self.write(".agent/story/主题A/a.md", "# 标题\n环绕飞行\n")
        shutil.rmtree(self.path(".agent"))
        self.assertIn("不存在，无法检索文档", self.fail("find", "环绕飞行"))

    def test_filters_by_slug_and_milestone_without_false_match(self):
        self.write(".agent/story/主题A/切片1/需求1_x.md", "# 需求\n环绕飞行\n")
        self.write(".agent/story/切片1/切片2/需求1_z.md", "# 需求\n环绕飞行\n")
        self.write(".agent/story/主题B/切片1/需求1_y.md", "# 需求\n环绕飞行\n")
        by_slug = self.ok("find", "环绕飞行", "--slug", "主题A")
        self.assertIn("主题A", by_slug)
        self.assertNotIn("主题B", by_slug)
        by_milestone = self.ok("find", "环绕飞行", "--milestone", "切片1")
        self.assertIn("主题A", by_milestone)
        self.assertIn("主题B", by_milestone)
        self.assertNotIn("切片2", by_milestone)

    def test_walk_skips_git_and_pycache(self):
        self.write(".agent/.git/x.md", "# 标题\n环绕飞行\n")
        self.write(".agent/__pycache__/y.md", "# 标题\n环绕飞行\n")
        self.write(".agent/story/主题A/keep.md", "# 标题\n环绕飞行\n")
        files = story_rsi.walk_md(str(self.path(".agent")))
        self.assertEqual([Path(item).name for item in files], ["keep.md"])

    def test_unreadable_file_is_skipped_with_warning(self):
        self.write(".agent/story/主题A/a.md", "内容")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("locked")):
            result = self.ok("find", "内容")
            self.assertIn("无命中", result)
            self.assertIn("跳过 1 个", result)

    @unittest.skipUnless(os.name == "nt", "目录联接只在 Windows 上创建")
    def test_junction_loop_does_not_recurse(self):
        self.write(".agent/story/主题A/a.md", "# 标题\n环绕飞行\n")
        link = self.path(".agent/story/主题A/loop")
        created = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.path(".agent"))],
                                 capture_output=True)
        if created.returncode != 0:
            self.skipTest("无法创建目录联接")
        # junction 要用 rmdir 移除：rmtree 会递归删掉它指向的内容。
        self.addCleanup(os.rmdir, link)
        files = story_rsi.walk_md(str(self.path(".agent")))
        self.assertEqual([Path(item).name for item in files], ["a.md"])
        self.assertIn("story/主题A/a.md", self.ok("find", "环绕飞行"))


class FactsTests(StoryRsiTestCase):
    """跨主题因果记忆 `.agent/facts.md` 的 init 曝光与 40 条硬上限告警。"""

    def test_init_reports_absent_and_counted_facts(self):
        self.setup_milestone()
        self.assertIn("facts -", self.ok("init"))
        self.write(
            ".agent/facts.md",
            "## 伤害与阵营\n\n"
            "- **条目一**：内容说明\n"
            "  - 缩进子行不单独计入\n"
            "-   \n"
            "## 网络与复制\n"
            "- **条目二**：内容说明\n",
        )
        out = self.ok("init")
        self.assertIn("facts yes (2条)", out)
        self.assertNotIn("超出", out)

    def test_init_warns_when_facts_exceed_limit(self):
        self.setup_milestone()
        lines = ["## 通用"] + [f"- **约束{i}**：说明" for i in range(1, story_rsi.FACTS_LIMIT + 2)]
        self.write(".agent/facts.md", "\n".join(lines) + "\n")
        out = self.ok("init")
        self.assertIn(f"facts yes ({story_rsi.FACTS_LIMIT + 1}条)", out)
        self.assertIn(f"超出 {story_rsi.FACTS_LIMIT} 条上限", out)

    def test_unreadable_facts_warns_without_crashing_init(self):
        self.setup_milestone()
        self.write(".agent/facts.md", "- **条目一**：说明\n")
        original_read = Path.read_text

        def flaky_read(path_self, *args, **kwargs):
            if path_self.name == "facts.md":
                raise PermissionError("locked")
            return original_read(path_self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", flaky_read):
            out = self.ok("init")
        self.assertIn("facts -", out)
        self.assertIn("无法读取 .agent/facts.md", out)


class LockTests(StoryRsiTestCase):
    """写锁：同一文件互斥、不同文件互不阻塞、并发写不丢更新。"""

    def lock_ledger(self):
        path = self.path(self.ledger_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def test_same_file_lock_times_out_with_error(self):
        path = self.lock_ledger()
        original = story_rsi.LOCK_TIMEOUT_SECONDS
        story_rsi.LOCK_TIMEOUT_SECONDS = 0.2
        self.addCleanup(setattr, story_rsi, "LOCK_TIMEOUT_SECONDS", original)
        with story_rsi.file_lock(path):
            with self.assertRaises(story_rsi.StoryError):
                with story_rsi.file_lock(path):
                    pass

    def test_different_files_do_not_block_each_other(self):
        with story_rsi.file_lock(self.lock_ledger()):
            self.ok("milestone", "create", "切片1")
            out = self.ok("next-id", "主题B", "requirement", "并发")
        self.assertIn("requirement 1 主题B", out)

    def test_concurrent_processes_keep_all_updates(self):
        self.setup_milestone()
        self.ok("next-id", "主题A", "requirement", "起始")
        scripts = str(Path(story_rsi.__file__).parent)
        program = (
            "import sys\n"
            f"sys.path.insert(0, {scripts!r})\n"
            "import story_rsi\n"
            "for index in range(3):\n"
            "    story_rsi.main(['--cwd', sys.argv[1], 'next-id', '主题A', 'requirement', '并发'])\n"
        )
        workers = [
            subprocess.Popen([sys.executable, "-c", program, str(self.root)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            for _ in range(2)
        ]
        for worker in workers:
            _, err = worker.communicate()
            self.assertEqual(worker.returncode, 0, err)
        data = self.doc(self.ledger_path())
        self.assertEqual(data["requirement"], 7)
        self.assertEqual(len(data["items"]), 7)
        self.assertEqual(sorted(item["id"] for item in data["items"]), list(range(1, 8)))


if __name__ == "__main__":
    unittest.main()
