"""Text-only Windows CLI test target; no global keyboard or mouse injection.

Bind an explicitly selected process and one initially blank editor. Recheck
process creation time, image, window and focus before every text chunk. Text
is addressed to that editor even if focus changes during delivery.
"""

from __future__ import annotations

import asyncio
import ctypes
import ntpath
import time
import unicodedata
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

from ..commands import Command
from .events import OSEvent
from .windows import _editor_message, focused_notepad, notepad_editors

MAX_DOCUMENT_UNITS = 16_384


def utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


@dataclass(frozen=True)
class Identity:
    pid: int
    created: int
    image: str
    window: int
    editor: int


class NotepadTarget:
    def __init__(self, pid: int):
        if pid < 1:
            raise ValueError("a positive Notepad PID is required")
        self.pid = pid
        self.health_check: Callable[[], None] | None = None
        self.stop: Callable[[str], None] | None = None
        self.failed = False
        self.expected = ""
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetWindowThreadProcessId.restype = wintypes.DWORD
        self.user.GetForegroundWindow.argtypes = []
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetAncestor.restype = wintypes.HWND
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.kernel.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self.kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        self.kernel.GetProcessTimes.restype = wintypes.BOOL
        candidates = []
        for editor, length in notepad_editors().items():
            if self._pid(editor) == pid and length == 0:
                candidates.append(self._identity(editor))
        if len(candidates) != 1:
            raise ValueError("select a process with exactly one identifiable blank Notepad editor")
        self.bound = candidates[0]
        self.image = self.bound.image

    def _pid(self, window: int) -> int:
        pid = wintypes.DWORD()
        if not self.user.GetWindowThreadProcessId(window, ctypes.byref(pid)):
            raise ValueError("cannot identify Notepad window owner")
        return pid.value

    def _identity(self, editor: int) -> Identity:
        pid = self._pid(editor)
        window = self.user.GetAncestor(editor, 2)
        if not window or pid != self.pid or self._pid(window) != pid:
            raise ValueError("Notepad target changed")
        handle = self.kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            raise ValueError("cannot inspect Notepad process")
        try:
            size = wintypes.DWORD(32768)
            image = ctypes.create_unicode_buffer(size.value)
            if not self.kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
                raise ValueError("cannot identify Notepad executable")
            path = ntpath.normcase(image.value)
            if ntpath.basename(path) != "notepad.exe":
                raise ValueError("target process is not Notepad")
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not self.kernel.GetProcessTimes(handle, *map(ctypes.byref, (created, exited, kernel, user))):
                raise ValueError("cannot identify Notepad process lifetime")
            stamp = created.dwHighDateTime << 32 | created.dwLowDateTime
            return Identity(pid, stamp, path, window, editor)
        finally:
            self.kernel.CloseHandle(handle)

    def check(self) -> None:
        if self.failed:
            raise ValueError("Notepad verification failed; restart with a new blank test document")
        if self.health_check:
            self.health_check()
        if self._identity(self.bound.editor) != self.bound:
            raise ValueError("Notepad process or editor changed")
        if self.user.GetForegroundWindow() != self.bound.window:
            raise ValueError("the selected Notepad window is not foreground")
        focus = focused_notepad(self.bound.window)
        if focus is None or focus[0] != self.bound.editor:
            raise ValueError("the selected Notepad editor is not focused")

    def check_command(self, cmd: Command) -> None:
        if cmd.verb in {"done", "say", "wait", "note", "task", "answer", "inspect"}:
            return
        if cmd.verb == "release" and cmd.args.get("key") == "all":
            return
        if cmd.verb != "type":
            raise ValueError(
                "Notepad test permits plain text only; no keys, clicks, app management or terminal actions"
            )
        self.check_text(cmd.args["text"])
        self.check()

    @staticmethod
    def check_text(text: str) -> None:
        if any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text):
            raise ValueError("Notepad test text cannot contain control characters, format characters or line breaks")

    async def wait_for_focus(self, killswitch, timeout: float = 10) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not killswitch.stopped:
            try:
                self.check()
                return True
            except (OSError, ValueError):
                if self.failed or killswitch.stopped:
                    return False
                await asyncio.sleep(0.05)
        return False

    def _read(self) -> str:
        """Bound allocation and cross-process reads; never inspect another window."""
        self.check()
        length = _editor_message(self.bound.editor, 0x000E)  # WM_GETTEXTLENGTH
        if not 0 <= length <= MAX_DOCUMENT_UNITS:
            raise ValueError("Notepad document exceeds the verification limit")
        buf = ctypes.create_unicode_buffer(length + 1)
        copied = _editor_message(self.bound.editor, 0x000D, length + 1, buf)  # WM_GETTEXT
        if copied != length or utf16_units(buf.value) != length:
            raise ValueError("Notepad text changed during verification")
        self.check()
        return buf.value

    def _selection(self) -> tuple[int, int]:
        self.check()
        start, end = wintypes.DWORD(), wintypes.DWORD()
        _editor_message(self.bound.editor, 0x00B0, ctypes.byref(start), ctypes.byref(end))  # EM_GETSEL
        return start.value, end.value

    def write(self, text: str) -> None:
        try:
            self.check_text(text)
            expected = self.expected + text
            if utf16_units(expected) > MAX_DOCUMENT_UNITS:
                raise ValueError("Notepad document exceeds the verification limit")
            if self._read() != self.expected:
                raise ValueError("Notepad document changed outside the test")
            cursor = utf16_units(self.expected)
            if self._selection() != (cursor, cursor):
                raise ValueError("Notepad selection must be collapsed at the verified end")
            self.check()
            # EM_REPLACESEL targets this editor and supports Undo. No SendInput.
            _editor_message(self.bound.editor, 0x00C2, 1, ctypes.c_wchar_p(text))
            if self._read() != expected:
                raise ValueError("Notepad insertion could not be verified; do not retry")
            cursor = utf16_units(expected)
            if self._selection() != (cursor, cursor):
                raise ValueError("Notepad selection changed during insertion; do not retry")
            self.expected = expected
        except (OSError, ValueError) as exc:
            self.failed = True
            if self.stop:
                self.stop("Notepad verification failed; insertion may be partial")
            raise ValueError(f"Notepad verification failed: {exc}; insertion may be partial; do not retry") from exc


class NotepadTextBackend:
    name = "notepad-test-text"

    def __init__(self, target: NotepadTarget):
        self.target = target

    def post(self, event: OSEvent) -> None:
        if event.kind != "unicode" or event.flags:
            raise ValueError("Notepad test backend refuses global input")
        self.target.write(event.text or "")
