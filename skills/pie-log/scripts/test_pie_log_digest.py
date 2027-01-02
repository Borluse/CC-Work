"""pie_log_digest.py 的单元测试：覆盖日志解析、归一化、多行块、边界畸形行与 CLI 行为。

运行：python -m unittest discover -s skills/pie-log/scripts -p "test_*.py"
"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import pie_log_digest as digest


class PieLogDigestTestCase(unittest.TestCase):
    """每个测试使用独立临时目录构造样例日志。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write_log(self, name, content):
        path = self.root / name
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8", newline="")
        return path

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = digest.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()


class ParsingAndStatsTests(PieLogDigestTestCase):
    def test_basic_stats_and_source_location_variants(self):
        log = self.write_log(
            "basic.log",
            "\n".join([
                "Log file open, 11/20/26 14:50:40",
                "LogConfig: CVar r.VSync = 0",
                "[2026.11.20-14.50.41:100][  0]LogGame: [PlayerMgr.cpp:433 HandleSync] ok",
                "[2026.11.20-14.50.41:200][  1]LogGame: Warning: [ItemUtil.h:88] missing item 42",
                "[2026.11.20-14.50.41:300][999]NetSync: Error: [NetChannel.cpp:12:] timeout 500ms",
                "[2026.11.20-14.50.41:400][  0]LogCore: Fatal: crash at .cpp:99 ignored",
                "[2026.11.20-14.50.42:000][  1]Log file closed, 11/20/26 14:50:42",
            ]) + "\n",
        )
        stats = digest.analyze_log(str(log))
        self.assertEqual(stats["total_lines"], 7)
        self.assertEqual(stats["ts_lines"], 5)
        self.assertEqual(stats["boot_lines"], 2)
        self.assertEqual(stats["cont_lines"], 0)
        self.assertEqual(stats["err_lines"], 3)
        self.assertEqual(stats["opens"], 1)
        self.assertEqual(stats["closes"], 1)
        self.assertEqual(stats["first_ts"], "2026.11.20-14.50.41:100")
        self.assertEqual(stats["last_ts"], "2026.11.20-14.50.42:000")
        self.assertEqual(stats["wraps"], 1)
        self.assertEqual(stats["fmax"], 999)
        self.assertEqual(stats["loc_counts"]["PlayerMgr.cpp"], 1)
        self.assertEqual(stats["loc_counts"]["ItemUtil.h"], 1)
        self.assertEqual(stats["loc_counts"]["NetChannel.cpp"], 1)
        self.assertNotIn(".cpp", stats["loc_counts"])

        report = digest.format_report(stats, 8)
        self.assertNotIn("没有 Log file closed", report)
        self.assertIn("帧号在 0..999 循环，日志内回绕 1 次", report)

    def test_signature_normalization_preserves_english_words(self):
        msg = (
            "Effect Added Exceeded Deadlock Feedback Defer RefCount AABB Exec "
            "ptr=0x00007ff6a1b2c3d4 alt=0XDEAD "
            "guid=550e8400-e29b-41d4-a716-446655440000 "
            "hash=a1b2c3d4e5f6 count=1234"
        )
        normalized = digest.normalize_signature(msg)
        for word in ("Effect", "Added", "Exceeded", "Deadlock", "Feedback", "Defer", "RefCount", "AABB", "Exec"):
            self.assertIn(word, normalized)
        self.assertIn("ptr=<HEX>", normalized)
        self.assertIn("alt=<HEX>", normalized)
        self.assertIn("guid=<GUID>", normalized)
        self.assertIn("hash=<HEX>", normalized)
        self.assertIn("count=<n>", normalized)

    def test_equal_length_multiline_blocks_do_not_overwrite(self):
        lines = ["Log file open, 11/20/26 14:50:40"]
        # 三个同长度（60 行续行）的多行块，最后一个直接到 EOF
        for idx in range(1, 4):
            lines.append(f"[2026.11.20-14.50.4{idx}:000][  {idx}]DumpCat: [Block{idx}.cpp:{idx}0 Dump] start")
            for k in range(60):
                lines.append(f"  [Callstack] frame_{idx}_{k}")
        log = self.write_log("blocks.log", "\n".join(lines) + "\n")

        stats = digest.analyze_log(str(log))
        self.assertEqual(len(stats["blocks"]), 3)
        self.assertEqual([b[0] for b in stats["blocks"]], [60, 60, 60])
        headers = [b[2] for b in stats["blocks"]]
        self.assertEqual(headers, [
            "DumpCat | Block1.cpp:10",
            "DumpCat | Block2.cpp:20",
            "DumpCat | Block3.cpp:30",
        ])

    def test_unclosed_vs_untimestamped_close_and_concatenated_logs(self):
        lines = [
            "Log file open, 11/20/26 14:50:40",
            "BootLine1",
            "[2026.11.20-14.50.41:000][ 50]LogInit: first session",
            "Log file closed, 11/20/26 14:50:42",
            "Log file open, 11/20/26 15:00:00",
        ]
        # 第二段启动段超过 50 行，不应被误并入前一段作为多行块
        lines.extend([f"SecondBoot_{i}" for i in range(60)])
        lines.append("[2026.11.20-15.00.01:000][  1]LogInit: second session")
        lines.append("Log file closed, 11/20/26 15:00:05")
        log = self.write_log("concat.log", "\n".join(lines) + "\n")

        stats = digest.analyze_log(str(log))
        self.assertEqual(stats["opens"], 2)
        self.assertEqual(stats["closes"], 2)
        self.assertEqual(stats["cont_lines"], 0)
        self.assertEqual(stats["blocks"], [])
        # 第二段帧号重新从 1 开始，不应计为回绕
        self.assertEqual(stats["wraps"], 0)
        report = digest.format_report(stats, 8)
        self.assertIn("Log file open 2 次、closed 2 次", report)

    def test_crlf_frameless_nocategory_and_cross_day_minutes(self):
        lines = [
            "[2026.11.20-23.59.59:000]LogInit: Loaded [AssetA]",
            "[2026.11.21-23.59.59:000][  0]Ensure condition failed: false",
            "[2026.11.21-23.59.59:100][  1]plain text without colon",
        ]
        log = self.write_log("edge.log", "\r\n".join(lines) + "\r\n")

        stats = digest.analyze_log(str(log))
        self.assertEqual(stats["cat_counts"]["LogInit"], 1)
        self.assertEqual(stats["cat_counts"]["<无类别>"], 2)
        self.assertNotIn("Ensure condition failed", stats["cat_counts"])
        self.assertEqual(stats["minute_counts"]["11.20-23.59"], 1)
        self.assertEqual(stats["minute_counts"]["11.21-23.59"], 2)

        report = digest.format_report(stats, 8)
        self.assertNotIn("\r", report)

    def test_nul_bytes_invalid_utf8_and_anomaly_sampling_and_cjk_truncation(self):
        long_cjk = "中文错误详情" * 40
        raw = (
            b"[2026.11.20-14.50.41:000][  0]LogCore: binary \x00\xff\xfe tail\r\n"
            + "\n".join(
                f"[2026.11.20-14.50.41:{i:03d}][  1]LogCore: Error: Fatal error #{i} {long_cjk}"
                for i in range(20)
            ).encode("utf-8")
            + b"\n"
        )
        log = self.write_log("crash.log", raw)

        stats = digest.analyze_log(str(log))
        self.assertEqual(stats["anomaly_count"], 20)
        self.assertEqual(len(stats["anomaly_samples"]), digest.MAX_ANOMALY_SAMPLES)
        for _, sample_text in stats["anomaly_samples"]:
            self.assertLessEqual(len(sample_text), digest.MAX_ANOMALY_LINE_LEN)


class CliTests(PieLogDigestTestCase):
    def test_cli_success_and_error_cases(self):
        log = self.write_log(
            "ok.log",
            "[2026.11.20-14.50.41:000][  0]LogTemp: Warning: test 123\n",
        )
        code, out, err = self.run_cli(str(log), "5")
        self.assertEqual(code, 0, err)
        self.assertIn("== 概览:", out)
        self.assertIn("Warning | test <n>", out)
        self.assertIn("标记行数 0", out)

        code, _, err = self.run_cli(str(self.root / "missing.log"))
        self.assertEqual(code, 1)
        self.assertIn("文件不存在", err)

        code, _, err = self.run_cli(str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("不是普通文件", err)

        code, _, err = self.run_cli(str(log), "0")
        self.assertEqual(code, 1)
        self.assertIn("正整数", err)


if __name__ == "__main__":
    unittest.main()
