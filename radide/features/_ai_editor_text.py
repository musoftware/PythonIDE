"""Editor access and prompt helpers of the AI editor features (ai_editor.py)."""
from __future__ import annotations

import re
from pathlib import Path
from PyQt6.QtCore import QPoint

from .. import ai


INLINE_KEY = "ai/inline/enabled"


DELAY_KEY = "ai/inline/delay"


ANSWER_LANG_KEY = "ai/answer_language"


LANG_NOTE = {"Arabic": "Write the whole answer in Arabic (اكتب الإجابة كاملة باللغة العربية), "
                       "keep code and identifiers as they are."}


ANSWER_LANGS = [("English", "English"), ("Arabic", "العربية (Arabic)")]


_WIN = None                       # the last MainWindow this feature was installed into


def _settings():
    return ai.settings()


def _bool(v, default=False) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).lower() in ("1", "true", "yes", "on")


def inline_enabled() -> bool:
    return _bool(_settings().value(INLINE_KEY, True), True)


def inline_delay() -> int:
    try:
        return max(150, min(3000, int(_settings().value(DELAY_KEY, 450))))
    except (TypeError, ValueError):
        return 450


def answer_language() -> str:
    v = str(_settings().value(ANSWER_LANG_KEY, "English") or "English")
    return v if v in dict(ANSWER_LANGS) else "English"


def _remember_win(win) -> None:
    global _WIN
    _WIN = win


def _win_of(widget):
    w = widget.window() if widget is not None else None
    if w is not None and hasattr(w, "_ai_editor"):
        return w
    return _WIN


def ready(p) -> tuple[bool, str]:
    """p.available(), but a local server (Ollama / LM Studio) is always tried: radide.ai starts
    Ollama on demand, and a busy server can miss the quick detection probe - the request itself
    then reports a clear error."""
    ok, why = p.available()
    if not ok and p.kind == "local" and p.enabled():
        return True, ""
    return ok, why


def _log(win, text: str):
    try:
        win.log(text)
    except Exception:  # noqa: BLE001
        pass


def _status(win, text: str, ms: int = 5000):
    try:
        win.statusBar().showMessage(text, ms)
    except Exception:  # noqa: BLE001
        pass


# ============================================================================ editor helpers
def is_monaco(ed) -> bool:
    return hasattr(ed, "resolve_inline")


def editor_path(ed) -> str:
    return str(getattr(ed, "path", "") or "")


def editor_language(ed) -> str:
    if hasattr(ed, "language_id"):
        try:
            lang = ed.language_id()
            if not lang.startswith("rad-"):
                return lang
        except Exception:  # noqa: BLE001
            pass
    plugin = getattr(ed, "plugin", None)
    if plugin is not None and getattr(plugin, "display_name", ""):
        return plugin.display_name
    from ..ai.context import lang_of
    return lang_of(editor_path(ed)) or "text"


def get_selection(ed) -> tuple[int, int, int, int]:
    """(l1, c1, l2, c2) ordered, 0-based."""
    if hasattr(ed, "_selection") and is_monaco(ed):
        l1, c1, l2, c2 = ed._selection
    else:
        cur = ed.textCursor()
        doc = ed.document()
        a, b = sorted((cur.anchor(), cur.position()))
        ba, bb = doc.findBlock(a), doc.findBlock(b)
        l1, c1, l2, c2 = ba.blockNumber(), a - ba.position(), bb.blockNumber(), b - bb.position()
    if (l2, c2) < (l1, c1):
        l1, c1, l2, c2 = l2, c2, l1, c1
    return l1, c1, l2, c2


def get_cursor(ed) -> tuple[int, int]:
    return tuple(ed.getCursorPosition())


def editor_lines(ed) -> list[str]:
    return ed.toPlainText().split("\n")


def text_of_range(ed, rng) -> str:
    l1, c1, l2, c2 = rng
    lines = editor_lines(ed)
    if l1 >= len(lines):
        return ""
    if l1 == l2:
        return lines[l1][c1:c2]
    return "\n".join([lines[l1][c1:]] + lines[l1 + 1:l2] + [lines[min(l2, len(lines) - 1)][:c2]])


def offset_of(text: str, line: int, col: int) -> int:
    lines = text.split("\n")
    line = max(0, min(line, len(lines) - 1))
    return sum(len(x) + 1 for x in lines[:line]) + min(col, len(lines[line]))


def full_lines(ed, l1: int, l2: int) -> tuple[int, int, int, int]:
    lines = editor_lines(ed)
    l2 = min(l2, len(lines) - 1)
    return l1, 0, l2, len(lines[l2])


def selection_scope(ed, whole_limit: int = 200, around: int = 25):
    """Range an AI command works on: the selection (whole lines), else the whole file when it is
    small, else the lines around the cursor."""
    l1, c1, l2, c2 = get_selection(ed)
    if (l1, c1) != (l2, c2):
        if l2 > l1 and c2 == 0:
            l2 -= 1
        return full_lines(ed, l1, l2), "selection"
    lines = editor_lines(ed)
    if len(lines) <= whole_limit:
        return full_lines(ed, 0, len(lines) - 1), "file"
    line = get_cursor(ed)[0]
    return full_lines(ed, max(0, line - around), min(len(lines) - 1, line + around)), "lines"


def replace_range(ed, rng, new_text: str) -> None:
    l1, c1, l2, c2 = rng
    ed.beginUndoAction()
    try:
        ed.setSelection(l1, c1, l2, c2)
        ed.replaceSelectedText(new_text)
    finally:
        ed.endUndoAction()


def set_whole_text(ed, text: str) -> None:
    lines = editor_lines(ed)
    replace_range(ed, (0, 0, len(lines) - 1, len(lines[-1])), text)


def caret_point(ed, callback, line: int | None = None) -> None:
    """callback(QPoint top_left_in_editor, line_height) of the caret (or of the selection start)."""
    if is_monaco(ed):
        def got(v):
            try:
                x, y, h = (int(v[0]), int(v[1]), int(v[2] or 18))
            except Exception:  # noqa: BLE001
                x, y, h = 40, 40, 18
            callback(QPoint(x, y), h)
        if ed._ready:
            ed.page().runJavaScript("radCaretPoint()", got)
        else:
            got(None)
        return
    try:
        r = ed.cursorRect()
        p = ed.viewport().mapTo(ed, r.topLeft())
        callback(p, r.height())
    except Exception:  # noqa: BLE001
        callback(QPoint(40, 40), 18)


def indent_of(s: str) -> str:
    return s[:len(s) - len(s.lstrip(" \t"))]


def common_indent(text: str) -> str:
    ind = None
    for ln in text.split("\n"):
        if not ln.strip():
            continue
        i = indent_of(ln)
        if ind is None or len(i) < len(ind):
            ind = i
    return ind or ""


def reindent(text: str, base: str) -> str:
    """Move a block so its least-indented lines start with *base*."""
    cur = common_indent(text)
    out = []
    for ln in text.split("\n"):
        if not ln.strip():
            out.append("")
            continue
        out.append(base + (ln[len(cur):] if ln.startswith(cur) else ln.lstrip()))
    return "\n".join(out)


def strip_fences(text: str) -> str:
    """The code of an answer: its (longest) fenced block, else the text without stray fences."""
    blocks = ai.extract_code_blocks(text or "")
    if blocks:
        return max(blocks, key=lambda b: len(b[1]))[1] if len(blocks) > 1 else blocks[0][1]
    t = (text or "").strip("\n")
    t = re.sub(r"^\s*```[\w#+.\-]*[^\n]*\n?", "", t)
    t = re.sub(r"\n?```\s*$", "", t)
    return t


def partial_code(text: str) -> str:
    """While streaming: the code inside the (first, possibly unclosed) fence; '' before it opens."""
    m = re.search(r"```[\w#+.\-]*[^\n]*\n", text)
    if not m:
        return "" if "```" in text or not text.strip() else text
    body = text[m.end():]
    end = body.find("\n```")
    return body if end < 0 else body[:end]


def fit_replacement(original: str, new: str, insert: bool, cur_indent: str = "") -> str:
    """Make a model's replacement fit the range it replaces (indentation, final newline)."""
    new = new.replace("\r\n", "\n")
    if insert:
        if "\n" in new.strip("\n"):
            body = reindent(new.strip("\n"), cur_indent)
            return body[len(cur_indent):] if body.startswith(cur_indent) else body.lstrip()
        return new.strip("\n").lstrip() if cur_indent else new.strip("\n")
    base = common_indent(original)
    if original.strip() and new.strip() and common_indent(new) != base:
        new = reindent(new, base)            # the model shifted the whole block (or dropped its indent)
    if original.endswith("\n") and not new.endswith("\n"):
        new += "\n"
    elif not original.endswith("\n"):
        new = new.rstrip("\n")
    return new


# ============================================================================ prompts
EDIT_SYSTEM = ("You are an expert programmer working inside an IDE. You rewrite one part of a file according "
               "to the user's instruction. Reply with ONLY the complete replacement code for that part, in a "
               "single fenced code block. Keep the surrounding indentation and coding style. Do not repeat the "
               "code before or after the part, do not add explanations.")


INSERT_SYSTEM = ("You are an expert programmer working inside an IDE. You write new code that is inserted at the "
                 "cursor according to the user's instruction. Reply with ONLY that code in a single fenced code "
                 "block, indented for the cursor position. No explanations.")


def _fence(lang: str, text: str) -> str:
    f = "```"
    while f in text:
        f += "`"
    return f"{f}{lang}\n{text}\n{f}"


def edit_prompt(ed, rng, instruction: str, extra: str = "") -> tuple[str, str]:
    """(system, user) for rewriting *rng* of the editor (or inserting at it when it is empty)."""
    lines = editor_lines(ed)
    l1, c1, l2, c2 = rng
    lang = editor_language(ed)
    name = Path(editor_path(ed)).name or "untitled"
    insert = (l1, c1) == (l2, c2)
    before = "\n".join(lines[max(0, l1 - 80):l1])
    after = "\n".join(lines[l2 + 1:l2 + 41])
    if insert:
        cur = lines[l1] if l1 < len(lines) else ""
        before = "\n".join(lines[max(0, l1 - 80):l1] + [cur[:c1] + "<CURSOR>" + cur[c1:]])
        user = (f"File: {name} (language: {lang})\n\nCode around the cursor (context, do not repeat it):\n"
                f"{_fence(lang, before + chr(10) + after)}\n\n")
    else:
        part = text_of_range(ed, rng)
        whole = len(lines) <= l2 - l1 + 1
        user = f"File: {name} (language: {lang})\n\n"
        if before.strip():
            user += f"Code before the part (context only):\n{_fence(lang, before)}\n\n"
        user += ("The whole file to rewrite:\n" if whole else "THE PART TO REWRITE:\n") + _fence(lang, part) + "\n\n"
        if after.strip():
            user += f"Code after the part (context only):\n{_fence(lang, after)}\n\n"
    if extra:
        user += extra.rstrip() + "\n\n"
    user += f"Instruction: {instruction}"
    return (INSERT_SYSTEM if insert else EDIT_SYSTEM), user


ACTIONS = {
    # id: (menu text, kind, instruction)   kind: edit = rewrite + diff, ask = explanation window
    "explain": ("Explain", "ask", "Explain what this code does, step by step, and point out anything surprising "
                "or wrong."),
    "fix": ("Fix", "edit", "Find and fix the bugs in this code (errors, wrong logic, edge cases). Keep the "
            "behaviour that is correct."),
    "refactor": ("Refactor", "edit", "Refactor this code to be cleaner and easier to read without changing its "
                 "behaviour (better names, smaller functions, remove duplication)."),
    "comments": ("Add Comments", "edit", "Add short helpful comments to this code. Do not change the code itself."),
    "docs": ("Generate Docs", "edit", "Add documentation comments (docstrings / doc comments in the usual style "
             "of the language) to every function, class and module in this code. Do not change the code itself."),
    "tests": ("Generate Tests", "ask", "Write unit tests for this code using the usual test framework of the "
              "language. Put all the test code in one fenced code block, then explain briefly how to run them."),
}


def _ask_system() -> str:
    lang = answer_language()
    return ("You are an expert programmer helping inside an IDE. Use Markdown with fenced code blocks. "
            f"Write your answer in {lang}" + (" (keep code, identifiers and technical terms as they are)."
                                               if lang != "English" else "."))
