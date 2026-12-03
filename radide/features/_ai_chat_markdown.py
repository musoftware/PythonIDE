"""Markdown rendering and code applying of the AI chat (ai_chat.py)."""
from __future__ import annotations

import html
import re
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtCore import QUrl, pyqtSignal


try:  # the chat view; a QTextBrowser is the fallback
    from PyQt6.QtWebEngineCore import QWebEnginePage
    from PyQt6.QtWebEngineWidgets import QWebEngineView
except Exception:  # noqa: BLE001
    QWebEngineView = None
    QWebEnginePage = None


ACT_HOST = "radchat.invalid"


SHELL_LANGS = {"bash", "sh", "shell", "console", "powershell", "ps1", "pwsh", "cmd", "bat", "batch", "zsh",
               "terminal", "ps"}


SYSTEM_PROMPT = (
    "You are the AI assistant inside RAD IDE, a Visual-Studio-style IDE (Windows Forms-like designer; Python, "
    "VB, Ring, PHP and web projects). Help the user program.\n"
    "- Answer in the language of the user's question (an Arabic question gets an Arabic answer); keep code, "
    "identifiers, commands and file names in English.\n"
    "- Use Markdown. Put code in fenced blocks with a language tag.\n"
    "- When you give a complete new version of a file, put its path after the language, e.g. "
    "```python path=src/main.py, and give the whole file. For a small change give only the changed "
    "function or block.\n"
    "- 'Context from the IDE' sections before the question contain files, the selection, errors etc."
)


HISTORY_CHARS = 48000


# ============================================================================ text direction
_RTL = re.compile("[֐-ࣿיִ-﷿ﹰ-﻿]")


_STRONG = re.compile("[A-Za-zÀ-ɏͰ-ϿЀ-ӿ֐-ࣿיִ-﷿ﹰ-﻿]")


def text_dir(text: str) -> str:
    """'rtl' when the first strong letter is Arabic / Hebrew (like HTML dir=auto), else 'ltr'.
    Markdown syntax, code spans and links are skipped."""
    t = re.sub(r"`[^`]*`|\]\([^)]*\)|https?://\S+", " ", text or "")
    m = _STRONG.search(t)
    return "rtl" if m and _RTL.match(m.group(0)) else "ltr"


LRM = "‎"


# an @ that starts a mention (not inside a word / an e-mail address) and has no LRM before it yet
_MENTION_AT = re.compile(r"(?<![\w‎])@(?=[\w\"]|$)", re.M)


def ltr_mentions(text: str) -> str:
    """Put an invisible LEFT-TO-RIGHT MARK before each @mention of a right-to-left line: '@' is a neutral
    character, so in Arabic text "@selection" was displayed as "selection@".  Display only - strip LRM
    (strip_lrm) before the text is sent."""
    if not text or "@" not in text:
        return text
    return "\n".join(_MENTION_AT.sub(LRM + "@", ln) if "@" in ln and text_dir(ln) == "rtl" else ln
                     for ln in text.split("\n"))


def strip_lrm(text: str) -> str:
    return text.replace(LRM, "")


# ============================================================================ highlighting
_ALIASES = {"vb": "vbnet", "vba": "vbnet", "form": "json", "ps1": "powershell", "pwsh": "powershell",
            "shell": "bash", "sh": "bash", "console": "bash", "cmd": "batch", "bat": "batch", "js": "javascript",
            "ts": "typescript", "py": "python", "html5": "html", "c++": "cpp", "c#": "csharp", "cs": "csharp"}


def highlight(code: str, lang: str) -> str:
    """HTML (spans with Pygments classes inside .hl) - plain escaped text when Pygments is missing."""
    lang = (lang or "").lower()
    try:
        from pygments import highlight as _hl
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import get_lexer_by_name
        from pygments.util import ClassNotFound
    except Exception:  # noqa: BLE001
        return html.escape(code)
    if not lang or lang in ("text", "plain", "txt", "ring"):
        return html.escape(code)
    try:
        lexer = get_lexer_by_name(_ALIASES.get(lang, lang), stripnl=False, ensurenl=False)
    except ClassNotFound:
        return html.escape(code)
    except Exception:  # noqa: BLE001
        return html.escape(code)
    try:
        return _hl(code, lexer, HtmlFormatter(nowrap=True)).rstrip("\n")
    except Exception:  # noqa: BLE001
        return html.escape(code)


def pygments_css(dark: bool) -> str:
    try:
        from pygments.formatters import HtmlFormatter
        style = "github-dark" if dark else "vs"
        try:
            return HtmlFormatter(style=style).get_style_defs(".hl")
        except Exception:  # noqa: BLE001
            return HtmlFormatter(style="monokai" if dark else "default").get_style_defs(".hl")
    except Exception:  # noqa: BLE001
        return ""


# ============================================================================ markdown
class CodeBlock:
    __slots__ = ("lang", "code", "path", "info", "closed")

    def __init__(self, lang, code, path, info, closed):
        self.lang, self.code, self.path, self.info, self.closed = lang, code, path, info, closed


_FENCE_OPEN = re.compile(r"^(\s*)(`{3,}|~{3,})\s*(.*)$")


_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")


_HR = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")


_LIST = re.compile(r"^(\s*)([-*+]|\d{1,4}[.)])\s+(.*)$")


_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


_PATH_IN_LINE = re.compile(r"[`*\"']*((?:[\w.\-]+[/\\])*[\w.\-]+\.[A-Za-z0-9]{1,8})[`*\"']*:?\s*$")


_FILE_WORDS = re.compile(r"(?i)\b(file|path|filename|ملف)\b")


def fence_path(info: str, before: str = "") -> str:
    """The file path of a code block: ```python path=src/a.py | ```python:src/a.py | ```src/a.py |
    a preceding line such as **src/a.py** or `File: src/a.py`."""
    info = (info or "").strip()
    m = re.search(r"""(?:path|file|filename|title)\s*[=:]\s*["']?([^"'\s]+)""", info, re.I)
    if m:
        return m.group(1)
    first = info.split()[0] if info.split() else ""
    if ":" in first and not re.match(r"^[A-Za-z]:[\\/]", first):
        cand = first.split(":", 1)[1]
        if "." in cand or "/" in cand:
            return cand
    if first and ("/" in first or "\\" in first or re.search(r"\.[A-Za-z0-9]{1,8}$", first)) and \
            not re.fullmatch(r"[\w+#-]+", first):
        return first
    rest = info.split()[1:] if len(info.split()) > 1 else []
    for tok in rest:
        if re.search(r"\.[A-Za-z0-9]{1,8}$", tok) and not tok.startswith("{"):
            return tok.strip("\"'")
    line = (before or "").strip()
    if line and len(line) < 160:
        m = _PATH_IN_LINE.search(line)
        if m:
            cand = m.group(1)
            short = len(line) < 60 or _FILE_WORDS.search(line) or line.startswith(("**", "`", "#"))
            if short and not cand[0].isdigit() and not re.fullmatch(r"\d+(\.\d+)*", cand):
                return cand
    return ""


def fence_lang(info: str) -> str:
    first = (info or "").strip().split()[0] if (info or "").strip() else ""
    first = first.split(":", 1)[0] if ":" in first and not re.match(r"^[A-Za-z]:[\\/]", first) else first
    if "=" in first or "/" in first or "\\" in first:
        return ""
    if "." in first:                  # ```main.py -> python
        ext = first.rsplit(".", 1)[1].lower()
        return {"py": "python", "js": "javascript", "ts": "typescript", "php": "php", "html": "html", "css": "css",
                "vb": "vb", "ring": "ring", "json": "json", "sql": "sql", "md": "markdown", "sh": "bash",
                "ps1": "powershell"}.get(ext, ext)
    return first.lower().strip("{}.")


class _Md:
    """A small Markdown renderer made for chat answers that are still streaming (an unclosed
    fence is a code block).  Every block gets dir="rtl|ltr" from its own text."""

    def __init__(self, act_url):
        self.blocks: list[CodeBlock] = []
        self.act_url = act_url          # act_url(action, block_index) -> href or None (no buttons)

    # ---------------------------------------------------------- inline
    def inline(self, text: str) -> str:
        out, pos = [], 0
        for m in re.finditer(r"(`+)(.+?)\1", text):
            out.append(self._inline_plain(text[pos:m.start()]))
            out.append(f'<code dir="ltr">{html.escape(m.group(2).strip())}</code>')
            pos = m.end()
        out.append(self._inline_plain(text[pos:]))
        return "".join(out)

    def _inline_plain(self, s: str) -> str:
        links = []

        def keep(h):
            links.append(h)
            return f"\x00{len(links) - 1}\x00"

        def link(m):
            label, url = m.group(1), m.group(2).strip()
            if not re.match(r"(?i)^(https?|mailto|file):", url):
                return keep(f'<a href="{self._open_url(url)}">{html.escape(label)}</a>')
            return keep(f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>')
        s = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", link, s)
        s = re.sub(r"(?i)\bhttps?://[^\s<>()\"']+[^\s<>()\"'.,;:!?]",
                   lambda m: keep(f'<a href="{html.escape(m.group(0), quote=True)}">{html.escape(m.group(0))}</a>'),
                   s)
        s = html.escape(s, quote=False)
        s = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<![\w])__(?=\S)(.+?)(?<=\S)__(?![\w])", r"<b>\1</b>", s)
        s = re.sub(r"(?<![*\w])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![*\w])", r"<i>\1</i>", s)
        s = re.sub(r"(?<![\w])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w])", r"<i>\1</i>", s)
        s = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<s>\1</s>", s)
        return re.sub(r"\x00(\d+)\x00", lambda m: links[int(m.group(1))], s)

    def _open_url(self, target: str) -> str:
        return f"https://{ACT_HOST}/open?p={QUrl.toPercentEncoding(target).data().decode()}"

    # ---------------------------------------------------------- blocks
    def render(self, text: str) -> str:
        return self._blocks((text or "").replace("\r\n", "\n").split("\n"))

    def _blocks(self, lines: list[str]) -> str:
        out, i, n = [], 0, len(lines)
        para: list[str] = []
        last_text = ""

        def flush():
            nonlocal para, last_text
            if para:
                raw = "\n".join(para)
                body = "<br>".join(self.inline(x.strip()) for x in para)
                out.append(f'<p dir="{text_dir(raw)}">{body}</p>')
                last_text = para[-1]
                para = []

        while i < n:
            line = lines[i]
            m = _FENCE_OPEN.match(line)
            if m and (m.group(2)[0] == "~" or "`" not in m.group(3)):
                before = para[-1] if para else last_text
                flush()
                indent, fence, info = len(m.group(1)), m.group(2), m.group(3)
                body, i, closed = [], i + 1, False
                while i < n:
                    cl = lines[i]
                    if re.match(rf"^\s*{re.escape(fence[0])}{{{len(fence)},}}\s*$", cl):
                        closed = True
                        i += 1
                        break
                    body.append(cl[indent:] if cl[:indent].strip() == "" else cl)
                    i += 1
                out.append(self._code(info, "\n".join(body), before, closed))
                last_text = ""
                continue
            if not line.strip():
                flush()
                i += 1
                continue
            h = _HEADING.match(line)
            if h:
                flush()
                lvl = min(len(h.group(1)) + 1, 6) if len(h.group(1)) < 6 else 6
                out.append(f'<h{lvl} dir="{text_dir(h.group(2))}">{self.inline(h.group(2))}</h{lvl}>')
                last_text = h.group(2)
                i += 1
                continue
            if _HR.match(line) and not para:
                out.append("<hr>")
                i += 1
                continue
            if re.match(r"^\s{0,3}>", line):
                flush()
                q = []
                while i < n and re.match(r"^\s{0,3}>", lines[i]):
                    q.append(re.sub(r"^\s{0,3}>\s?", "", lines[i]))
                    i += 1
                inner = self._blocks(q)
                out.append(f'<blockquote dir="{text_dir(" ".join(q))}">{inner}</blockquote>')
                continue
            if "|" in line and i + 1 < n and _TABLE_SEP.match(lines[i + 1]) and lines[i + 1].count("-") >= 3:
                flush()
                rows = [line]
                i += 2
                while i < n and "|" in lines[i] and lines[i].strip():
                    rows.append(lines[i])
                    i += 1
                out.append(self._table(rows))
                continue
            lm = _LIST.match(line)
            if lm and (not para or lm.group(2)[0].isdigit() or lm.group(2) in "-*+"):
                flush()
                i = self._list(lines, i, out)
                continue
            para.append(line)
            i += 1
        flush()
        return "".join(out)

    def _list(self, lines, i, out) -> int:
        n = len(lines)
        first = _LIST.match(lines[i])
        base = len(first.group(1))
        ordered = first.group(2)[0].isdigit()
        start = int(re.match(r"\d+", first.group(2)).group(0)) if ordered else 1
        items: list[list[str]] = []
        while i < n:
            line = lines[i]
            m = _LIST.match(line)
            if m and len(m.group(1)) <= base + 1 and (m.group(2)[0].isdigit() == ordered):
                items.append([m.group(3)])
                i += 1
                continue
            if m and len(m.group(1)) <= base + 1:
                break                    # another kind of list starts
            if not line.strip():
                j = i + 1
                while j < n and not lines[j].strip():
                    j += 1
                if j < n and (len(lines[j]) - len(lines[j].lstrip()) > base + 1 or
                              (_LIST.match(lines[j]) and len(_LIST.match(lines[j]).group(1)) <= base + 1
                               and _LIST.match(lines[j]).group(2)[0].isdigit() == ordered)):
                    if items:
                        items[-1].append("")
                    i += 1
                    continue
                break
            indent = len(line) - len(line.lstrip())
            if indent > base or (items and not _FENCE_OPEN.match(line) and not _HEADING.match(line)):
                if items:
                    cut = min(indent, base + 4) if indent > base else 0
                    items[-1].append(line[cut:] if indent > base else line)
                    i += 1
                    continue
            break
        tag = "ol" if ordered else "ul"
        st = f' start="{start}"' if ordered and start != 1 else ""
        all_text = " ".join(" ".join(x) for x in items)
        parts = []
        for it in items:
            # dedent continuation lines (nested lists / code)
            body = [it[0]] + [x[2:] if x.startswith("  ") else x for x in it[1:]]
            inner = self._blocks(body)
            if inner.startswith("<p ") and inner.count("<p ") == 1 and inner.endswith("</p>"):
                inner = inner[inner.index(">") + 1:-4]
            parts.append(f'<li dir="{text_dir(it[0])}">{inner}</li>')
        out.append(f'<{tag}{st} dir="{text_dir(all_text)}">{"".join(parts)}</{tag}>')
        return i

    def _table(self, rows: list[str]) -> str:
        def cells(r):
            r = r.strip()
            if r.startswith("|"):
                r = r[1:]
            if r.endswith("|"):
                r = r[:-1]
            return [c.strip() for c in re.split(r"(?<!\\)\|", r)]
        head = cells(rows[0])
        d = text_dir(" ".join(head + [c for r in rows[1:] for c in cells(r)]))
        h = "".join(f"<th>{self.inline(c)}</th>" for c in head)
        body = "".join("<tr>" + "".join(f"<td>{self.inline(c)}</td>" for c in cells(r)) + "</tr>" for r in rows[1:])
        return f'<div class="tablewrap"><table dir="{d}"><thead><tr>{h}</tr></thead><tbody>{body}</tbody></table></div>'

    def _code(self, info: str, code: str, before: str, closed: bool) -> str:
        lang = fence_lang(info)
        path = fence_path(info, before)
        idx = len(self.blocks)
        self.blocks.append(CodeBlock(lang, code, path, info, closed))
        label = html.escape(lang or "text")
        if path:
            label += f' <span class="path">{html.escape(path)}</span>'
        btns = ""
        if self.act_url is not None and closed:
            acts = [("copy", "Copy", "Copy to the clipboard"),
                    ("insert", "Insert", "Insert at the cursor of the current editor"),
                    ("apply", "Apply", "Apply to the file (shows the changes first)"),
                    ("newfile", "New file", "Save as a new file")]
            if lang in SHELL_LANGS:
                acts.append(("run", "Run", "Run in the Terminal"))
            btns = "".join(f'<a class="btn" title="{t}" href="{self.act_url(a, idx)}">{label_}</a>'
                           for a, label_, t in acts)
        return (f'<div class="code" dir="ltr"><div class="code-head"><span class="lang">{label}</span>'
                f'<span class="btns">{btns}</span></div>'
                f'<pre dir="ltr"><code class="hl">{highlight(code, lang)}</code></pre></div>')


def render_markdown(text: str, act_url=None) -> tuple[str, list[CodeBlock]]:
    md = _Md(act_url)
    return md.render(text), md.blocks


# ============================================================================ smart apply
def _strip_indent(lines):
    ind = [len(x) - len(x.lstrip()) for x in lines if x.strip()]
    return min(ind) if ind else 0


def _trivial(s: str) -> bool:
    s = s.strip()
    return len(s) < 4 or s in ("{", "}", "};", "end", "End If", "End Sub", "</div>", "?>", "<?php", "pass",
                               "else:", "try:", "return", "endif", "next", "loop", "wend")


def smart_apply(old: str, snippet: str) -> tuple[str | None, str]:
    """Merge a code block into a file -> (new text, how) where how is 'empty' | 'whole' | 'block'; (None, '')
    when the block does not match a part of the file."""
    old = (old or "").replace("\r\n", "\n")
    snip = (snippet or "").replace("\r\n", "\n").rstrip("\n")
    if not old.strip():
        return snip + "\n", "empty"
    a = old.split("\n")
    b = snip.split("\n")
    nonempty_a = [x for x in a if x.strip()]
    nonempty_b = [x for x in b if x.strip()]
    if not nonempty_b:
        return None, ""
    import difflib
    ratio = difflib.SequenceMatcher(None, [x.strip() for x in nonempty_a], [x.strip() for x in nonempty_b],
                                    autojunk=False).ratio()
    if len(nonempty_b) >= 0.6 * len(nonempty_a) or (ratio >= 0.6 and len(nonempty_b) >= 0.4 * len(nonempty_a)):
        out = snip + ("\n" if old.endswith("\n") else "")
        return out, "whole"
    first = next(x for x in b if x.strip())
    last = next(x for x in reversed(b) if x.strip())
    cands = [k for k, x in enumerate(a) if x.strip() == first.strip()] if not _trivial(first) else []
    if not cands:
        return None, ""
    best = None
    nb = len(b)
    for i in cands:
        j_end = None
        # 1) the last line of the snippet closes the block
        hits = [j for j in range(i, min(len(a), i + 3 * nb + 20)) if a[j].strip() == last.strip()]
        if hits and len(nonempty_b) > 1 and not _trivial(last):
            j_end = min(hits, key=lambda j: abs((j - i + 1) - nb)) + 1
        if j_end is None or len(nonempty_b) == 1:
            # 2) indentation block (Python, VB-ish) or braces
            ind = len(a[i]) - len(a[i].lstrip())
            if "{" in a[i] and a[i].count("{") > a[i].count("}"):
                depth, j = 0, i
                while j < len(a):
                    depth += a[j].count("{") - a[j].count("}")
                    j += 1
                    if depth <= 0:
                        break
                j_end = j
            else:
                j = i + 1
                while j < len(a) and (not a[j].strip() or len(a[j]) - len(a[j].lstrip()) > ind):
                    j += 1
                while j > i + 1 and not a[j - 1].strip():
                    j -= 1
                j_end = j if len(nonempty_b) > 1 else i + 1
        score = difflib.SequenceMatcher(None, [x.strip() for x in a[i:j_end]], [x.strip() for x in b]).ratio()
        if best is None or score > best[0]:
            best = (score, i, j_end)
    score, i, j_end = best
    if score < 0.25 and len(nonempty_b) > 2:
        return None, ""
    # keep the file's indentation
    old_ind = len(a[i]) - len(a[i].lstrip())
    new_ind = len(first) - len(first.lstrip())
    shift = old_ind - new_ind
    if shift > 0:
        b = [(" " * shift + x) if x.strip() else x for x in b]
    elif shift < 0:
        b = [x[-shift:] if x[:-shift].strip() == "" else x for x in b]
    return "\n".join(a[:i] + b + a[j_end:]), "block"


if QWebEnginePage is not None:
    class _Page(QWebEnginePage):
        action = pyqtSignal(QUrl)

        def acceptNavigationRequest(self, url, nav_type, is_main):  # noqa: N802
            if url.host() == ACT_HOST:
                self.action.emit(url)
                return False
            if nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
                QDesktopServices.openUrl(url)
                return False
            return super().acceptNavigationRequest(url, nav_type, is_main)

        def javaScriptConsoleMessage(self, level, message, line, source):  # noqa: N802
            pass
else:
    _Page = None
