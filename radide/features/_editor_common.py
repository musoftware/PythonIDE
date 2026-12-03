"""Editor access helpers shared by the parts of editor_extras.py."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from PyQt6.QtCore import QCoreApplication, Qt
from PyQt6.QtWidgets import QToolBar


WEB = Path(__file__).resolve().parent.parent / "web"


JS_FILE = WEB / "editor_extras.js"


DIFF_HTML = WEB / "diff.html"


KEYMAPS = [("vs", "Visual Studio"), ("vscode", "VS Code"), ("vim", "Vim"), ("emacs", "Emacs (basic)")]


KEYMAP_KEY = "editor/keymap"


_WINS: list = []              # weak references to the windows this feature is installed in


_JS_CACHE: dict = {}


# ============================================================================ helpers
def _is_test() -> bool:
    return QCoreApplication.organizationName().upper().startswith("RADIDE-TEST")


def user_dir() -> Path:
    """Where user snippets and macros live (%LOCALAPPDATA%\\RADIDE\\editor; a temp folder for tests)."""
    if _is_test():
        base = Path(tempfile.gettempdir()) / "RADIDE-TEST" / "editor"
    else:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RADIDE" / "editor"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _js_text() -> str:
    st = JS_FILE.stat().st_mtime
    if _JS_CACHE.get("mtime") != st:
        _JS_CACHE["text"] = JS_FILE.read_text(encoding="utf-8")
        _JS_CACHE["mtime"] = st
    return _JS_CACHE["text"]


def _monaco_class():
    try:
        from ..monaco_editor import MonacoEditor
        return MonacoEditor
    except Exception:  # noqa: BLE001 - no QtWebEngine: the builtin editor is used
        return None


def is_monaco(ed) -> bool:
    return ed is not None and hasattr(ed, "_js") and hasattr(ed, "page")


def rx(ed, code: str) -> None:
    """Run *code* in an editor page once window.radex exists (queued until editor_extras.js is injected)."""
    if not is_monaco(ed):
        return
    wrapped = (f"(function(){{var f=function(){{{code}}};"
               f"if(window.radex){{f();}}else{{(window.__radexQ=window.__radexQ||[]).push(f);}}}})();")
    ed._js(wrapped)


def rx_eval(ed, expr: str, callback) -> None:
    """Evaluate a JavaScript expression in a ready editor page and pass the result to *callback*."""
    if not is_monaco(ed):
        callback(None)
        return
    ed.page().runJavaScript(f"(function(){{try{{return {expr};}}catch(e){{return null;}}}})()", callback)


def _ext(win):
    return getattr(win, "_editor_extras", None)


def _win_for(widget):
    w = widget.window() if widget is not None else None
    if w is not None and _ext(w) is not None:
        return w
    for ref in reversed(_WINS):
        w = ref()
        if w is not None:
            return w
    return None


def _editors(win) -> list:
    cls = _monaco_class()
    if cls is None:
        return []
    return [e for e in win.findChildren(cls)]


def current_editor(win):
    """The editor of the current tab (CodeView / ModuleView / web file), or None."""
    w = win.tabs.currentWidget() if hasattr(win, "tabs") else None
    if w is None:
        return None
    ed = getattr(w, "editor", None)
    if ed is not None:
        return ed
    cls = _monaco_class()
    if cls is not None and isinstance(w, cls):
        return w
    return None


def _tab_widget_of(win, widget):
    w = widget
    while w is not None:
        if win.tabs.indexOf(w) >= 0:
            return w
        w = w.parentWidget()
    return None


def _language(path) -> str:
    try:
        from ..monaco_editor import language_for_path
        lang = language_for_path(Path(path))
    except Exception:  # noqa: BLE001
        lang = "plaintext"
    return "plaintext" if lang == "custom" else lang


def _read_text(path: Path) -> tuple[str, bool]:
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), crlf


def _write_text(path: Path, text: str, crlf: bool) -> None:
    data = text.replace("\r\n", "\n")
    if crlf:
        data = data.replace("\n", "\r\n")
    Path(path).write_bytes(data.encode("utf-8"))


def _theme_mod():
    from .. import theme
    return theme


def _style_toolbar(tb: QToolBar):
    tb.setIconSize(tb.iconSize())
    tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
