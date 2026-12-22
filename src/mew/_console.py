"""Minimal terminal rendering: ANSI styles, column tables, line filling, and
the formatting of times, byte counts and counters as text.

It needs no third-party dependency. A cell carries its style out of band,
so ``[label]`` needs no escaping. Long cells in a table's one flexible column
are left-ellipsized, and :func:`fill` lays out parts on lines without splitting any.
There is no East-Asian width handling.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from typing import Any, TextIO

# ANSI SGR codes of the styles mew uses.
_SGR = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "cyan": "36"}

# Text and its style, a key of _SGR or None.
Span = tuple[str, str | None]
# Plain text, or spans of different styles.
Cell = str | list[Span]

COL_SEP = " │ "
# A name narrowed below this no longer identifies anything.
_FLEX_FLOOR = 20


def error(message: str) -> None:
    """Print ``mew: error: <message>`` to stderr. A ``hint:`` line in it prints as is."""
    print(f"mew: error: {message}", file=sys.stderr)


def warn(message: str) -> None:
    """Print ``mew: warning: <message>`` to stderr. A ``hint:`` line in it prints as is."""
    print(f"mew: warning: {message}", file=sys.stderr)


def fill(parts: list[str], width: int, *, indent: str, hang: str, sep: str) -> list[str]:
    """Lay ``parts`` out on lines no wider than ``width``, never splitting one.

    The first line starts with ``indent``, the others with ``hang``. A part too
    long for a line of its own is right-ellipsized.
    """
    lines: list[str] = []
    for part in parts:
        if lines and len(lines[-1]) + len(sep) + len(part) <= width:
            lines[-1] += sep + part
        else:
            lead = hang if lines else indent
            lines.append(lead + truncate_right(part, max(1, width - len(lead))))
    return lines


def discard(*fds: int) -> None:
    """Point the file descriptors ``fds`` at the null device, so writes to them go nowhere."""
    null = os.open(os.devnull, os.O_WRONLY)
    try:
        for fd in fds:
            os.dup2(null, fd)
    finally:
        os.close(null)


def sgr(text: str, *styles: str | None, enabled: bool = True) -> str:
    """Wrap ``text`` in ANSI codes for ``styles``, a no-op when disabled or empty."""
    names = [s for s in styles if s]
    if not enabled or not names or not text:
        return text
    codes = ";".join(_SGR[s] for s in names)
    return f"\x1b[{codes}m{text}\x1b[0m"


def color_enabled(stream: TextIO) -> bool:
    """Whether to emit ANSI: honor ``NO_COLOR`` / ``FORCE_COLOR``, else TTY detection."""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def _terminal_width() -> int:
    """Return the width of the screen in columns.

    The width is ``COLUMNS``, else the width of the terminal on stdout, stderr or
    ``/dev/tty``, so piped output still fits the screen, else 80.
    """
    import shutil

    if columns := shutil.get_terminal_size((0, 0)).columns:  # COLUMNS, else stdout
        return columns
    try:
        return os.get_terminal_size(2).columns or 80
    except OSError:
        pass
    try:
        fd = os.open("/dev/tty", os.O_RDONLY)
    except OSError:  # no controlling terminal, as in CI, or on Windows
        return 80
    try:
        return os.get_terminal_size(fd).columns or 80
    except OSError:
        return 80
    finally:
        os.close(fd)


# Keep table columns aligned on redirected streams with a legacy encoding.
_ASCII_TABLE = str.maketrans({"│": "|", "─": "-", "…": ".", "—": "-", "·": "*", "×": "x"})


class Terminal:
    """An output stream with a width in columns and a color setting.

    By default, each print uses the current terminal width.

    Parameters
    ----------
    file : TextIO, optional
        The stream to write to, ``sys.stdout`` by default.
    width : int, optional
        A fixed width in columns.
        By default, check ``COLUMNS``, then stdout, stderr and ``/dev/tty`` in order.
        Fall back to 80 columns.
    color : bool, optional
        Whether to print ANSI colors.
        By default, ``NO_COLOR`` disables colors and otherwise ``FORCE_COLOR`` enables them.
        With neither set, use colors if ``file`` is a terminal.
    """

    def __init__(
        self,
        *,
        file: TextIO | None = None,
        width: int | None = None,
        color: bool | None = None,
    ) -> None:
        self._file = file if file is not None else sys.stdout
        self._width = width
        self._color = color_enabled(self._file) if color is None else color

    @property
    def width(self) -> int:
        """The width in columns, fixed or else the terminal's current one."""
        return self._width if self._width is not None else _terminal_width()

    @property
    def color(self) -> bool:
        """Whether this terminal prints ANSI colors."""
        return self._color

    def print(self, obj: object = "") -> None:
        """Write ``obj`` and a newline.

        Parameters
        ----------
        obj : object, default ""
            Write ``str(obj)``.
            mew lays out tables across lines within :attr:`width`.
        """
        lines = obj.render(self.width, color=self._color) if isinstance(obj, Table) else [str(obj)]
        for line in lines:
            try:
                self._file.write(line + "\n")
            except UnicodeEncodeError as e:
                # Escape unrepresentable names without changing the caller's stream settings.
                safe = line.translate(_ASCII_TABLE).encode(e.encoding, "backslashreplace")
                self._file.write(safe.decode(e.encoding) + "\n")


def _visible_len(cell: Cell) -> int:
    if isinstance(cell, str):
        return len(cell)
    return sum(len(t) for t, _ in cell)


def truncate_left(text: str, width: int) -> str:
    """Keep the right side (the disambiguating suffix), prefixing an ellipsis."""
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return "…" + text[-(width - 1) :]


def truncate_right(text: str, width: int) -> str:
    """Keep the left side, appending an ellipsis."""
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "…"


def _format_cell(cell: Cell, width: int, justify: str, color: bool) -> str:
    if isinstance(cell, str):
        text = truncate_left(cell, width)
        pad = width - len(text)
        body = text
    else:  # styled spans, only used in fixed columns and so never truncated
        body = "".join(sgr(t, s, enabled=color) for t, s in cell)
        pad = max(0, width - _visible_len(cell))
    return " " * pad + body if justify == "right" else body + " " * pad


def markdown_code(text: str) -> str:
    """Quote a nonempty name as a Markdown code span."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    # Separate boundary backticks from the fence. Markdown strips one pair of
    # padding spaces unless the entire span consists of spaces.
    if (
        text.startswith("`")
        or text.endswith("`")
        or (text.startswith(" ") and text.endswith(" ") and text.strip(" "))
    ):
        text = f" {text} "
    return f"{fence}{text}{fence}"


class Table:
    """A simple column table: fixed columns sized to content, one flexible column.

    The flexible column (``flex=True``, e.g. the benchmark name) absorbs leftover
    width and is left-ellipsized when narrowed, but keeps ``_FLEX_FLOOR`` columns
    even if the table then overflows. Fixed columns are sized to their widest cell
    and right/left justified.
    """

    def __init__(self, title: str | None = None) -> None:
        self.title = title
        self._headers: list[str] = []
        self._justify: list[str] = []
        self._flex: int | None = None  # the flexible column's index
        self._rows: list[list[Cell]] = []

    def add_column(self, header: str, *, justify: str = "left", flex: bool = False) -> None:
        if flex:
            if self._flex is not None:
                raise ValueError("a table has at most one flexible column")
            self._flex = len(self._headers)
        self._headers.append(header)
        self._justify.append(justify)

    def add_row(self, *cells: Cell) -> None:
        self._rows.append(list(cells))

    def _natural_widths(self) -> list[int]:
        """Each column's width with nothing narrowed: its widest cell or header."""
        widths = [len(h) for h in self._headers]
        for row in self._rows:
            for i, cell in enumerate(row):
                widths[i] = max(widths[i], _visible_len(cell))
        return widths

    def _flex_floor(self, widths: list[int]) -> int:
        assert self._flex is not None
        return min(widths[self._flex], max(len(self._headers[self._flex]), _FLEX_FLOOR))

    def min_width(self) -> int:
        """The narrowest the table renders, its flexible column at its floor.

        A table wider than the screen at this width overflows it.
        """
        widths = self._natural_widths()
        if self._flex is not None:
            widths[self._flex] = self._flex_floor(widths)
        return sum(widths) + (len(widths) - 1) * len(COL_SEP)

    def render(self, width: int, *, color: bool = True) -> list[str]:
        widths = self._natural_widths()

        if (flex := self._flex) is not None:
            overhead = (len(self._headers) - 1) * len(COL_SEP)
            fixed = sum(w for i, w in enumerate(widths) if i != flex)
            avail = width - fixed - overhead
            widths[flex] = max(self._flex_floor(widths), min(widths[flex], avail))

        lines: list[str] = []
        if self.title:
            lines.append(sgr(self.title, "bold", enabled=color))
        cells = [
            _format_cell(h, w, j, False)
            for h, w, j in zip(self._headers, widths, self._justify, strict=True)
        ]
        # Padding sits outside a cell's styling, so trailing padding strips from any line.
        cells[-1] = cells[-1].rstrip(" ")
        lines.append(COL_SEP.join(sgr(c, "bold", enabled=color) for c in cells))
        lines.append(
            sgr("─" * (sum(widths) + (len(widths) - 1) * len(COL_SEP)), "dim", enabled=color)
        )
        lines.extend(
            COL_SEP.join(
                _format_cell(c, w, j, color)
                for c, w, j in zip(row, widths, self._justify, strict=True)
            ).rstrip(" ")
            for row in self._rows
        )
        return lines

    def markdown(self) -> list[str]:
        """The table as GitHub-flavored Markdown, with its title in bold above it.

        Styles drop, and the flexible column's cells, such as benchmark names,
        become code spans, so that brackets and underscores show as written.
        """

        def text(cell: Cell, i: int) -> str:
            s = cell if isinstance(cell, str) else "".join(t for t, _ in cell)
            if i == self._flex and s:
                s = markdown_code(s)
            # A pipe would end the cell, even inside a code span.
            return s.replace("|", r"\|")

        lines = [f"**{self.title}**", ""] if self.title else []
        lines.append("| " + " | ".join(text(h, -1) for h in self._headers) + " |")
        align = ("---:" if j == "right" else "---" for j in self._justify)
        lines.append("| " + " | ".join(align) + " |")
        lines.extend(
            "| " + " | ".join(text(c, i) for i, c in enumerate(row)) + " |" for row in self._rows
        )
        return lines


def fmt_time(ns: float | None) -> str:
    """Nanoseconds as ``7.00 s``, in the largest of s/ms/us/ns that keeps the value >= 1."""
    if ns is None:
        return "—"
    for threshold, unit in ((1e9, "s"), (1e6, "ms"), (1e3, "us")):
        if abs(ns) >= threshold:
            return f"{ns / threshold:.2f} {unit}"
    return f"{ns:.2f} ns"


def fmt_bytes(n: int | None) -> str:
    if n is None:
        return "—"
    for threshold, unit in ((1 << 30, "GB"), (1 << 20, "MB"), (1 << 10, "KB")):
        if n >= threshold:
            return f"{n / threshold:.1f} {unit}"
    return f"{n} B"


_BIG_SI = ("k", "M", "G", "T", "P", "E", "Z", "Y")
_BIG_IEC = ("Ki", "Mi", "Gi", "Ti", "Pi", "Ei", "Zi", "Yi")
_SMALL_SI = ("m", "u", "n", "p", "f", "a", "z", "y")


def human_readable(value: float, one_k: int, exponent: bool) -> str:
    """Google Benchmark's ``HumanReadableNumber`` (string_util.cc), one digit of precision."""
    sign, v, power = "-" if value < 0 else "", abs(value), 0
    if v > one_k - 1:
        scaled = v
        for i in range(len(_BIG_SI)):
            scaled /= one_k
            if scaled <= one_k - 1:
                v, power = scaled, i + 1
                break
    elif v < 0.01:  # values in [0.01, 1) print as they are
        scaled = v
        for i in range(len(_SMALL_SI)):
            scaled *= one_k
            if scaled >= 1:
                v, power = scaled, -(i + 1)
                break
    mantissa = f"{sign}{v:g}"
    if exponent:
        return f"{mantissa}*2^{power * 10}" if one_k == 1024 else f"{mantissa}e{power * 3}"
    if power > 0:
        return mantissa + (_BIG_IEC if one_k == 1024 else _BIG_SI)[power - 1]
    return mantissa + (_SMALL_SI[-power - 1] if power < 0 else "")


def fmt_counter(value: float | None, fmt: Mapping[str, Any] | None) -> str:
    """A counter value as Google Benchmark's console shows it, e.g. ``1.2Gi/s``.

    ``fmt`` is the counter's ``format`` record from a result row, if it has one.
    """
    if value is None:
        return "—"
    fmt = fmt or {}
    text = human_readable(value, fmt.get("one_k", 1000), fmt.get("exponent", False))
    if fmt.get("rate"):
        text += "s" if fmt.get("inverted") else "/s"
    return text


def plural(n: int, word: str) -> str:
    """``n`` and ``word``, with an ``s`` unless ``n`` is 1: ``1 run``, ``1,024 samples``."""
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def overflow(total: int, shown: int) -> str:
    """`` (+N more)`` when a message previewed only ``shown`` of ``total`` items."""
    return f" (+{total - shown} more)" if total > shown else ""
