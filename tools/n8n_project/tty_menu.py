"""Interactive ANSI single-select and multi-select terminal menus (stdlib only)."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import select as io_select
import shutil
import sys
from typing import Callable, TextIO

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - Windows fallback uses prompt()
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class MenuOption:
    """Single selectable entry rendered in an interactive terminal menu."""

    value: str
    label: str
    hint: str = ""
    selected: bool = False


def can_use_tty_menu(stream: TextIO | None = None) -> bool:
    """True only when stdin and target terminal stream are real POSIX TTYs."""
    target = sys.stderr if stream is None else stream
    if termios is None or tty is None:
        return False
    try:
        return bool(sys.stdin.isatty() and target.isatty())
    except (OSError, ValueError):
        return False


def _clip(text: str, width: int) -> str:
    if width <= 3 or len(text) <= width:
        return text[: max(1, width)]
    return text[: width - 1] + "…"


@dataclass
class MenuState:
    """Pure navigation/filtering/selection state for single and multi-select menus."""

    title: str
    options: list[MenuOption]
    multi: bool = False
    default_index: int = 0
    note: str = ""
    cursor: int = 0
    checked: set[str] = field(default_factory=set)
    filtering: bool = False
    filter_text: str = ""
    scroll: int = 0

    def __post_init__(self) -> None:
        if self.options:
            self.cursor = max(0, min(self.default_index, len(self.options) - 1))
        for option in self.options:
            if option.selected:
                self.checked.add(option.value)

    def filtered(self) -> list[MenuOption]:
        if not self.filter_text:
            return list(self.options)
        needle = self.filter_text.casefold()
        return [
            opt
            for opt in self.options
            if needle in opt.label.casefold() or needle in opt.hint.casefold() or needle in opt.value.casefold()
        ]

    def _clamp_cursor(self, count: int) -> None:
        self.cursor = 0 if count <= 0 else max(0, min(self.cursor, count - 1))

    def handle_key(self, key: str, *, page_size: int = 10) -> str | None:
        """Process one decoded key; return 'confirm' or None to keep navigating."""
        visible = self.filtered()
        if self.filtering:
            if key in {"\r", "\n"}:
                if visible:
                    return "confirm"
                return None
            if key == "ESC":
                self.filtering = False
                self.filter_text = ""
                self._clamp_cursor(len(self.options))
                return None
            if key in {"BACKSPACE", "\x7f", "\x08"}:
                self.filter_text = self.filter_text[:-1]
                self._clamp_cursor(len(self.filtered()))
                return None
            if key in {"UP", "DOWN", "PGUP", "PGDN", "HOME", "END"} or (self.multi and key == " "):
                pass
            elif len(key) == 1 and key.isprintable():
                self.filter_text += key
                self._clamp_cursor(len(self.filtered()))
                return None
        if key == "UP" and visible:
            self.cursor = (self.cursor - 1) % len(visible)
        elif key == "DOWN" and visible:
            self.cursor = (self.cursor + 1) % len(visible)
        elif key == "PGUP" and visible:
            self.cursor = max(0, self.cursor - max(1, page_size))
        elif key == "PGDN" and visible:
            self.cursor = min(len(visible) - 1, self.cursor + max(1, page_size))
        elif key == "HOME" and visible:
            self.cursor = 0
        elif key == "END" and visible:
            self.cursor = len(visible) - 1
        elif key == "/" and not self.filtering:
            self.filtering = True
            self.filter_text = ""
            self.cursor = 0
        elif key == "ESC" and self.filter_text:
            self.filter_text = ""
            self._clamp_cursor(len(self.options))
        elif key == " " and self.multi and visible:
            current = visible[self.cursor].value
            if current in self.checked:
                self.checked.remove(current)
            else:
                self.checked.add(current)
        elif key in {"a", "A"} and self.multi and visible:
            values = {opt.value for opt in visible}
            if values.issubset(self.checked):
                self.checked -= values
            else:
                self.checked |= values
        elif key in {"\r", "\n"}:
            return "confirm"
        elif key.isdigit() and visible and not self.filtering:
            index = int(key) - 1
            if key == "0":
                index = next((i for i, opt in enumerate(visible) if opt.value in {"todos", "direta", "__custom__"}), -1)
            if 0 <= index < len(visible):
                self.cursor = index
        return None

    def selected_values(self) -> list[str]:
        if self.multi:
            ordered = [opt.value for opt in self.options if opt.value in self.checked]
            return ordered
        visible = self.filtered()
        if not visible:
            return [self.options[0].value] if self.options else []
        self._clamp_cursor(len(visible))
        return [visible[self.cursor].value]

    def selected_labels(self) -> list[str]:
        chosen = set(self.selected_values())
        return [opt.label for opt in self.options if opt.value in chosen]

    def render_lines(self, *, cols: int = 80, max_rows: int = 12) -> list[str]:
        visible = self.filtered()
        self._clamp_cursor(len(visible))
        width = max(24, cols - 2)
        lines: list[str] = [f"\x1b[1;36m?\x1b[0m \x1b[1m{_clip(self.title, width - 2)}\x1b[0m"]
        if self.note:
            for note_line in self.note.splitlines():
                lines.append(f"  \x1b[2m{_clip(note_line, width - 2)}\x1b[0m")
        if self.filtering or self.filter_text:
            cursor_mark = "_" if self.filtering else ""
            filter_label = _clip(f"{self.filter_text}{cursor_mark} ({len(visible)}/{len(self.options)})", width - 10)
            lines.append(f"  Filtro: \x1b[33m{filter_label}\x1b[0m")
        if not visible:
            lines.append(_clip("  (nenhum item corresponde ao filtro; Esc limpa)", width))
        else:
            if self.cursor < self.scroll:
                self.scroll = self.cursor
            elif self.cursor >= self.scroll + max_rows:
                self.scroll = self.cursor - max_rows + 1
            self.scroll = max(0, min(self.scroll, max(0, len(visible) - max_rows)))
            window = visible[self.scroll : self.scroll + max_rows]
            for offset, option in enumerate(window):
                index = self.scroll + offset
                active = index == self.cursor
                pointer = "\x1b[36m❯\x1b[0m" if active else " "
                if self.multi:
                    box = "\x1b[32m[x]\x1b[0m" if option.value in self.checked else "[ ]"
                    prefix = f"{pointer} {box}"
                    prefix_width = 8
                else:
                    prefix = f"{pointer} [{index + 1}]"
                    prefix_width = 6 + len(str(index + 1))
                hint = f" — {option.hint}" if option.hint else ""
                body = _clip(f"{option.label}{hint}", max(8, width - prefix_width))
                styled = f"\x1b[1;36m{body}\x1b[0m" if active else body
                lines.append(f"  {prefix} {styled}")
            if len(visible) > max_rows:
                counter = _clip(f"(mostrando {self.scroll + 1}-{self.scroll + len(window)} de {len(visible)})", width - 2)
                lines.append(f"  \x1b[2m{counter}\x1b[0m")
        controls = (
            "↑/↓ move • Espaço marca • a todos • / filtra • Enter confirma"
            if self.multi
            else "↑/↓ move • PgUp/PgDn página • / filtra • Enter seleciona"
        )
        lines.append(f"  \x1b[2m{_clip('(' + controls + ')', width - 2)}\x1b[0m")
        return lines


def _read_key(fd: int) -> str:
    first = os.read(fd, 1)
    if not first:
        raise EOFError
    if first == b"\x03":
        raise KeyboardInterrupt
    if first == b"\x04":
        raise EOFError
    if first == b"\x1b":
        ready, _, _ = io_select.select([fd], [], [], 0.04)
        if not ready:
            return "ESC"
        second = os.read(fd, 1)
        if second in (b"[", b"O"):
            ready, _, _ = io_select.select([fd], [], [], 0.04)
            if not ready:
                return "ESC"
            third = os.read(fd, 1)
            mapping = {b"A": "UP", b"B": "DOWN", b"C": "RIGHT", b"D": "LEFT", b"H": "HOME", b"F": "END"}
            if third in mapping:
                return mapping[third]
            if third in (b"5", b"6", b"1", b"4"):
                ready, _, _ = io_select.select([fd], [], [], 0.04)
                tilde = os.read(fd, 1) if ready else b""
                if third == b"5" and tilde == b"~":
                    return "PGUP"
                if third == b"6" and tilde == b"~":
                    return "PGDN"
                if third == b"1" and tilde == b"~":
                    return "HOME"
                if third == b"4" and tilde == b"~":
                    return "END"
        return "ESC"
    if first in (b"\x7f", b"\x08"):
        return "BACKSPACE"
    byte = first[0]
    buf = bytearray(first)
    if byte >= 0xC0:
        needed = 1 if byte < 0xE0 else 2 if byte < 0xF0 else 3
        for _ in range(needed):
            ready, _, _ = io_select.select([fd], [], [], 0.04)
            if not ready:
                break
            buf.extend(os.read(fd, 1))
    return buf.decode("utf-8", errors="replace")


def tty_select(
    title: str,
    options: list[MenuOption],
    *,
    multi: bool = False,
    default_index: int = 0,
    note: str = "",
    stream: TextIO | None = None,
    key_reader: Callable[[int], str] = _read_key,
) -> list[str]:
    """Run an interactive TTY menu and return selected option value(s)."""
    target = sys.stderr if stream is None else stream
    if not options:
        return []
    state = MenuState(title=title, options=options, multi=multi, default_index=default_index, note=note)
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    drawn = 0
    try:
        tty.setraw(fd)
        while True:
            size = shutil.get_terminal_size((80, 24))
            max_rows = max(5, min(14, size.lines - 8))
            frame = state.render_lines(cols=size.columns, max_rows=max_rows)
            if drawn:
                target.write(f"\r\x1b[{drawn}A\x1b[J")
            target.write("\r\n".join(frame) + "\r\n")
            target.flush()
            drawn = len(frame)
            key = key_reader(fd)
            if state.handle_key(key, page_size=max_rows) == "confirm":
                chosen_labels = state.selected_labels()
                summary = ", ".join(chosen_labels) if chosen_labels else "(nenhum)"
                target.write(f"\r\x1b[{drawn}A\x1b[J")
                body = _clip(summary, max(12, size.columns - len(title) - 6))
                target.write(f"\x1b[32m✓\x1b[0m \x1b[1m{title}:\x1b[0m {body}\r\n")
                target.flush()
                drawn = 0
                return state.selected_values()
    except BaseException:
        if drawn:
            target.write(f"\r\x1b[{drawn}A\x1b[J")
            target.flush()
        raise
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
