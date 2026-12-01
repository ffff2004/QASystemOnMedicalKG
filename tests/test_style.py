import io
import os
import time
import unittest
from unittest.mock import patch

from style import Progress, Style


class Tty(io.StringIO):
    def isatty(self):
        return True


class Gbk(io.StringIO):
    """Writes the way a GBK terminal does: anything outside the code page cannot be written."""

    encoding = "gbk"

    def write(self, text):
        text.encode(self.encoding)
        return super().write(text)


def pipes():
    return io.StringIO(), io.StringIO()


class StyleTest(unittest.TestCase):
    def test_styling_is_off_for_piped_streams_unless_forced(self):
        self.assertFalse(Style("auto", out=pipes()[0], err=pipes()[1]).enabled)
        self.assertFalse(Style("never", out=Tty(), err=Tty()).enabled)
        self.assertTrue(Style("always", out=pipes()[0], err=pipes()[1]).enabled)
        self.assertTrue(Style("auto", out=pipes()[0], err=Tty()).enabled)

    def test_no_color_wins_even_on_a_terminal(self):
        with patch.dict(os.environ, {"NO_COLOR": "1"}):
            self.assertFalse(Style("auto", out=Tty(), err=Tty()).enabled)
            self.assertFalse(Style("always", out=Tty(), err=Tty()).enabled)

    def test_paint_adds_escape_codes_only_when_enabled(self):
        on = Style("always", out=pipes()[0], err=pipes()[1])
        off = Style("never", out=Tty(), err=Tty())
        self.assertEqual(on.paint("x", "31;1"), "\x1b[31;1mx\x1b[0m")
        self.assertEqual(off.paint("x", "31;1"), "x")
        self.assertEqual(on.strip("\x1b[31;1mx\x1b[0m"), "x")

    def test_roles_and_lines(self):
        on = Style("always", out=pipes()[0], err=pipes()[1])
        self.assertEqual(on.role("你", "36"), "\x1b[1;36m你\x1b[0m")
        self.assertEqual(on.accent("正在查询图谱"), "\x1b[36m正在查询图谱\x1b[0m")
        self.assertEqual(on.meta("· 3.2 秒"), "\x1b[2m· 3.2 秒\x1b[0m")
        self.assertEqual(on.error("密钥无效"), "\x1b[31m密钥无效\x1b[0m")


class ProgressTest(unittest.TestCase):
    def style(self, err):
        return Style("always", out=io.StringIO(), err=err)

    def test_without_a_terminal_each_status_is_a_line_and_the_summary_closes_it(self):
        err = io.StringIO()
        progress = Progress(self.style(err), err)
        self.assertFalse(progress.animated)
        progress.start("正在理解问题")
        progress.update("正在查询图谱")
        progress.stop("· 1 次图谱查询 · 3.2 秒")
        self.assertEqual(err.getvalue(), "\x1b[2m· 正在理解问题\x1b[0m\n\x1b[2m· 正在查询图谱\x1b[0m\n"
                                       "\x1b[2m· 1 次图谱查询 · 3.2 秒\x1b[0m\n")

    def test_on_a_terminal_the_line_is_redrawn_in_place_and_cleared_at_the_end(self):
        err = Tty()
        progress = Progress(self.style(err), err, interval=0.01)
        self.assertTrue(progress.animated)
        progress.start("正在查询图谱")
        time.sleep(0.15)
        progress.update("正在组织回答")
        progress.stop("完成")
        out = err.getvalue()
        frames = [line for line in out.split("\r\x1b[K") if "正在" in line]
        self.assertTrue(frames)
        self.assertTrue(all(Style.strip(line).endswith("s") for line in frames), frames)
        self.assertIn("正在组织回答", out)
        # The animated line is cleared and the summary is the last thing on the stream.
        self.assertTrue(out.endswith("\r\x1b[K\x1b[2m完成\x1b[0m\n"), out)

    def test_frames_fall_back_to_ascii_when_the_terminal_cannot_encode_them(self):
        gbk = Progress(self.style(Gbk()), Gbk())
        utf8 = Progress(self.style(io.StringIO()), io.StringIO())
        self.assertEqual(gbk.frames[0], "|")
        self.assertEqual(utf8.frames[0], "⠋")
        # Whatever the code page, every frame the progress line uses can actually be written.
        err = Gbk()
        progress = Progress(self.style(err), err)
        progress.start("正在查询图谱")
        self.assertIn("正在查询图谱", err.getvalue())
