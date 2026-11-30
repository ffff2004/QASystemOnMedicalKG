"""Terminal styling: colours, role labels and a progress line, all optional.

Output that is piped or redirected must stay free of escape codes, so styling is
enabled by detection (a terminal) or explicitly with "always"; NO_COLOR disables it.
"""

import os
import re
import sys
import threading
import time

_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_BRAILLE = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_ASCII = "|/-\\"
_CLEAR = "\r\x1b[K"


def _is_terminal(stream):
    return bool(stream is not None and getattr(stream, "isatty", lambda: False)())


def _windows_sequences(streams):
    """Switch on escape sequences for the Windows console; other platforms need nothing."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ids = [-11 if stream is sys.stdout else -12 for stream in streams if stream in (sys.stdout, sys.stderr)]
        for handle_id in ids or [-11, -12]:
            handle = ctypes.windll.kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:  # styling is cosmetic; never let it break a run
        pass


class Style:
    """Applies colours when enabled and returns plain text otherwise."""

    def __init__(self, mode="auto", *, out=None, err=None):
        if mode not in ("auto", "always", "never"):
            raise ValueError("样式必须是 auto、always 或 never。")
        forced = mode == "always" or (mode == "auto" and (_is_terminal(out) or _is_terminal(err)))
        self.enabled = forced and os.environ.get("NO_COLOR") is None
        self.out, self.err = out, err
        if self.enabled and (_is_terminal(out) or _is_terminal(err)):
            _windows_sequences([out, err])

    def paint(self, text, codes="0"):
        return f"\x1b[{codes}m{text}\x1b[0m" if self.enabled else text

    def role(self, label, colour):
        return self.paint(label, f"1;{colour}")

    def accent(self, text):
        return self.paint(text, "36")

    def meta(self, text):
        return self.paint(text, "2")

    def error(self, text):
        return self.paint(text, "31")

    @staticmethod
    def strip(text):
        return _ESCAPE.sub("", text)


def _frames(stream):
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        "⠋".encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return list(_ASCII)
    return list(_BRAILLE)


class Progress:
    """What is happening during a turn: an animated line on a terminal, plain lines otherwise.

    With a terminal a background thread keeps redrawing one line; every other write to the
    same stream must hold ``lock`` and go through ``trace`` so lines do not interleave.
    """

    def __init__(self, style, stream, interval=0.1):
        self.style, self.stream, self.interval = style, stream, interval
        self.frames = _frames(stream)
        self.animated = style.enabled and _is_terminal(stream)
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._frame = 0
        self._started = 0.0
        self.status = None

    def start(self, status=None):
        """Begin a turn; the line reads "正在思考" until the first status arrives.

        The animation is decided again here because pause() ends it for the rest of a turn.
        """
        self.status, self._started = status, time.perf_counter()
        self._stop.clear()
        self._thread = None
        self.animated = self.style.enabled and _is_terminal(self.stream)
        if self.animated:
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
        elif status is not None:
            self.update(status)

    def update(self, status):
        self.status = status
        if self.animated:
            with self.lock:
                self._redraw()
        elif self.style.enabled:
            self._write(self.style.meta(f"· {status}") + "\n")

    def line(self):
        self._frame += 1
        seconds = time.perf_counter() - self._started
        return f"{self.frames[self._frame % len(self.frames)]} {self.status or '正在思考'} · {seconds:.0f}s"

    def _redraw(self):
        self._write(_CLEAR + self.style.accent(self.line()))

    def _spin(self):
        while not self._stop.wait(self.interval):
            with self.lock:
                self._redraw()

    def trace(self, text):
        """Write one ordinary line without breaking the animated line."""
        with self.lock:
            if self.animated:
                self._write(_CLEAR)
            self._write(text + "\n")
            if self.animated:
                self._redraw()

    def stop(self, summary=None):
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        if self.style.enabled:
            with self.lock:
                self._write(_CLEAR if self.animated else "")
                if summary:
                    self._write(self.style.meta(summary) + "\n")

    def pause(self):
        """Hand the screen back before text is written to it.

        The animated line and anything written straight to the terminal share one cursor, so
        the next redraw would erase what was just printed. The animation stops, its line is
        cleared, and later statuses in this turn become ordinary lines.
        """
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None
        with self.lock:
            if self.animated:
                self._write(_CLEAR)
            self.animated = False

    def _write(self, text):
        self.stream.write(text)
        flush = getattr(self.stream, "flush", None)
        if flush is not None:
            flush()
