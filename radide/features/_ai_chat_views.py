"""Transcript and input widgets of the AI chat (ai_chat.py)."""
from __future__ import annotations

import json
import re
from PyQt6.QtWidgets import QCompleter, QPlainTextEdit, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget
from PyQt6.QtGui import QDesktopServices, QTextCursor, QTextOption
from PyQt6.QtCore import QStringListModel, QTimer, QUrl, Qt, pyqtSignal

from .. import theme
from ._ai_chat_markdown import ACT_HOST, LRM, QWebEngineView, _MENTION_AT, _Page, pygments_css, strip_lrm, text_dir
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ai_chat import ChatPanel


# ============================================================================ the transcript views
PAGE = """<!doctype html><html><head><meta charset="utf-8">
<style id="vars"></style><style id="hl"></style>
<style>
html,body{margin:0;padding:0;background:var(--rad-base);color:var(--rad-text);
 font:13px "Segoe UI","Segoe UI Variable",Tahoma,Arial,sans-serif;line-height:1.5}
#log{padding:8px 10px 24px 10px}
.msg{margin:0 0 12px 0;padding:6px 10px 8px 10px;border-radius:8px;overflow-wrap:anywhere}
.msg.user{background:var(--user-back);border:1px solid var(--rad-border)}
.msg.ai{background:transparent}
.who{font-size:11px;font-weight:600;color:var(--rad-muted);margin-bottom:2px;display:flex;gap:8px;
 direction:ltr;align-items:baseline}
.who .meta{font-weight:400}
.who .sp{flex:1}
.who a{font-weight:400}
p{margin:4px 0}
h2,h3,h4,h5,h6{margin:10px 0 4px 0;font-size:14px;color:var(--rad-heading)}
h2{font-size:15px}
ul,ol{margin:4px 0;padding-inline-start:22px}
li{margin:2px 0}
a{color:var(--rad-link);text-decoration:none}
a:hover{text-decoration:underline}
blockquote{margin:6px 0;padding:2px 10px;border-inline-start:3px solid var(--rad-border);color:var(--rad-muted)}
code{font-family:"Cascadia Mono",Consolas,"Courier New",monospace;font-size:12px;background:var(--code-back);
 padding:1px 4px;border-radius:3px;unicode-bidi:isolate}
.code{margin:6px 0;border:1px solid var(--rad-border);border-radius:6px;overflow:hidden;background:var(--code-back)}
.code-head{display:flex;align-items:center;gap:6px;padding:2px 6px;background:var(--code-head);
 font-size:11px;color:var(--rad-muted);direction:ltr}
.code-head .lang{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.code-head .path{color:var(--rad-text);margin-left:6px}
.code-head .btns{display:flex;gap:2px;flex-wrap:wrap;justify-content:flex-end}
.btn{padding:1px 7px;border-radius:4px;color:var(--rad-text)!important;border:1px solid transparent}
.btn:hover{background:var(--rad-base);border-color:var(--rad-border);text-decoration:none!important}
pre{margin:0;padding:8px 10px;overflow-x:auto;direction:ltr;text-align:left}
pre code{background:transparent;padding:0;font-size:12px;line-height:1.45;white-space:pre}
.hl{background:transparent!important}
table{border-collapse:collapse;margin:6px 0}
.tablewrap{overflow-x:auto}
th,td{border:1px solid var(--rad-border);padding:3px 8px;text-align:start}
th{background:var(--code-head)}
hr{border:0;border-top:1px solid var(--rad-border);margin:8px 0}
.ctx{margin-top:4px;font-size:11px;color:var(--rad-muted);direction:ltr}
.ctx span{display:inline-block;border:1px solid var(--rad-border);border-radius:9px;padding:0 7px;margin:2px 4px 0 0}
.err{color:var(--rad-error);border:1px solid var(--rad-error);border-radius:6px;padding:6px 8px;margin:4px 0;
 white-space:pre-wrap}
.note{color:var(--rad-muted);font-style:italic}
.cursor::after{content:"\\25CF";color:var(--rad-accent);animation:blink 1s steps(2,start) infinite;margin:0 3px}
@keyframes blink{to{visibility:hidden}}
.welcome{color:var(--rad-muted);padding:10px 4px}
.welcome h2{color:var(--rad-text)}
.welcome a.ex{display:block;margin:4px 0;padding:4px 8px;border:1px solid var(--rad-border);border-radius:6px;
 color:var(--rad-text)}
.welcome a.ex:hover{background:var(--user-back);text-decoration:none}
</style></head><body><div id="log"></div>
<script>
var log=document.getElementById('log');
function nearBottom(){return (window.innerHeight+window.scrollY)>=document.body.scrollHeight-60;}
function toBottom(){window.scrollTo(0,document.body.scrollHeight);}
function radTheme(vars,hl){document.getElementById('vars').textContent=vars;document.getElementById('hl').textContent=hl;}
function radAll(h){log.innerHTML=h;toBottom();}
function radSet(id,h,follow){var b=nearBottom();var e=document.getElementById(id);
 if(!e){e=document.createElement('div');log.appendChild(e);}
 e.outerHTML=h;if(b||follow)toBottom();}
function radRemove(id){var e=document.getElementById(id);if(e)e.remove();}
document.addEventListener('click',function(ev){var a=ev.target.closest('a.btn');
 if(a&&a.href.indexOf('/copy?')>0){var t=a.textContent;a.textContent='Copied';setTimeout(function(){a.textContent=t;},1200);}});
</script></body></html>"""


def page_css() -> tuple[str, str]:
    t = theme.current()
    from ..ai.diffview import _mix
    base, text = t["base"], t["text"]
    user = _mix(base, t["accent"], 0.10 if not t["dark"] else 0.16).name()
    code = _mix(base, t["text"], 0.04 if not t["dark"] else 0.06).name()
    head = _mix(base, t["text"], 0.09 if not t["dark"] else 0.12).name()
    vars_ = theme.css_vars() + f" :root {{ --user-back: {user}; --code-back: {code}; --code-head: {head}; " \
                               f"--rad-heading: {t['heading']}; }}"
    return vars_ + f" body {{ background: {base}; color: {text}; }}", pygments_css(bool(t["dark"]))


class WebTranscript(QWidget):
    """The transcript in a QWebEngineView: radSet(id, html) updates one message in place."""

    action = pyqtSignal(QUrl)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.view = QWebEngineView(self)
        self.page = _Page(self.view)
        self.page.setBackgroundColor(Qt.GlobalColor.transparent)
        self.view.setPage(self.page)
        self.page.action.connect(self.action)
        lay.addWidget(self.view)
        self.ready = False
        self._queue: list[str] = []
        self.page.loadFinished.connect(self._loaded)
        self.page.setHtml(PAGE, QUrl(f"https://{ACT_HOST}/chat"))
        self.restyle()

    def _loaded(self, ok):
        self.ready = True
        q, self._queue = self._queue, []
        for js in q:
            self.page.runJavaScript(js)

    def js(self, code: str):
        if self.ready:
            self.page.runJavaScript(code)
        else:
            self._queue.append(code)

    def restyle(self):
        v, h = page_css()
        self.js(f"radTheme({json.dumps(v)}, {json.dumps(h)});")
        try:
            from PyQt6.QtGui import QColor
            self.page.setBackgroundColor(QColor(theme.color("base")))
        except Exception:  # noqa: BLE001
            pass

    def set_all(self, html_: str):
        self.js(f"radAll({json.dumps(html_)});")

    def set_message(self, mid: str, html_: str, follow: bool = False):
        self.js(f"radSet({json.dumps(mid)}, {json.dumps(html_)}, {'true' if follow else 'false'});")

    def remove(self, mid: str):
        self.js(f"radRemove({json.dumps(mid)});")

    def run_js(self, code: str, callback):
        self.page.runJavaScript(code, callback)


class TextTranscript(QTextBrowser):
    """Fallback without QtWebEngine: the whole transcript is re-rendered."""

    action = pyqtSignal(QUrl)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._click)
        self._parts: dict[str, str] = {}
        self._order: list[str] = []
        self.ready = True

    def _click(self, url: QUrl):
        if url.host() == ACT_HOST:
            self.action.emit(url)
        else:
            QDesktopServices.openUrl(url)

    def restyle(self):
        v, h = page_css()
        self.document().setDefaultStyleSheet(
            "p,li{margin:2px 0} pre{background:%s} .who{color:%s} .err{color:%s}" % (
                theme.color("alt_base"), theme.color("muted"), theme.color("error")))
        self._render()

    def _render(self):
        sb = self.verticalScrollBar()
        at_end = sb.value() >= sb.maximum() - 30
        self.setHtml("".join(self._parts[k] for k in self._order))
        if at_end:
            sb.setValue(sb.maximum())

    def set_all(self, html_: str):
        self._parts = {"all": html_}
        self._order = ["all"]
        self._render()

    def set_message(self, mid, html_, follow=False):
        if "all" in self._parts and mid not in self._parts:
            pass
        if mid not in self._parts:
            self._order.append(mid)
        self._parts[mid] = html_
        self._render()

    def remove(self, mid):
        self._parts.pop(mid, None)
        if mid in self._order:
            self._order.remove(mid)
        self._render()

    def run_js(self, code, callback):
        callback(None)


# ============================================================================ the input box
class ChatInput(QPlainTextEdit):
    """Enter sends, Shift+Enter is a new line, @ opens the context completion, Up recalls the last question."""

    submit = pyqtSignal()

    def __init__(self, panel: "ChatPanel"):
        super().__init__(panel)
        self.panel = panel
        self.setPlaceholderText("Ask anything...  @ adds context (@file:, @selection, @problems ...).  "
                                "Enter sends, Shift+Enter = new line")
        self.setTabChangesFocus(True)
        opt = self.document().defaultTextOption()
        opt.setTextDirection(Qt.LayoutDirection.LayoutDirectionAuto)
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDefaultTextOption(opt)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.model = QStringListModel(self)
        self.completer = QCompleter(self.model, self)
        self.completer.setWidget(self)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.completer.activated[str].connect(self._insert_completion)
        self.textChanged.connect(self._ltr_mentions)
        self.textChanged.connect(self._fit)
        self._fit()

    def text(self) -> str:
        """The text without the display-only LRM marks."""
        return strip_lrm(self.toPlainText())

    def _ltr_mentions(self):
        """Keep @mentions readable inside Arabic text (see ltr_mentions): insert LRM marks in place, so
        the caret and the undo history stay where the user expects."""
        doc = self.document()
        if "@" not in doc.toPlainText():
            return
        block = doc.begin()
        spots = []
        while block.isValid():
            t = block.text()
            if "@" in t and text_dir(t) == "rtl":
                spots += [block.position() + m.start() for m in _MENTION_AT.finditer(t)]
            block = block.next()
        if not spots:
            return
        self.blockSignals(True)
        try:
            cur = QTextCursor(doc)
            cur.beginEditBlock()
            for pos in reversed(spots):
                cur.setPosition(pos)
                cur.insertText(LRM)
            cur.endEditBlock()
        finally:
            self.blockSignals(False)

    def _fit(self):
        doc_h = int(self.document().size().height() * self.fontMetrics().lineSpacing())
        h = max(2 * self.fontMetrics().lineSpacing(), min(doc_h, 12 * self.fontMetrics().lineSpacing())) + 12
        self.setFixedHeight(h)
        self._dir()

    def _dir(self):
        # each paragraph already follows its own first strong letter; align the placeholder / caret too
        d = text_dir(self.toPlainText())
        want = Qt.LayoutDirection.RightToLeft if d == "rtl" else Qt.LayoutDirection.LeftToRight
        if self.layoutDirection() != want and self.toPlainText().strip():
            self.setLayoutDirection(want)
        elif not self.toPlainText().strip() and self.layoutDirection() != Qt.LayoutDirection.LeftToRight:
            self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)

    def _token(self) -> tuple[str, int]:
        cur = self.textCursor()
        block = cur.block().text()
        col = cur.positionInBlock()
        left = block[:col]
        m = re.search(r'@(file:"[^"]*|[\w:./\\\-]*)$', left)
        return (m.group(0), len(m.group(0))) if m else ("", 0)

    def _insert_completion(self, text: str):
        tok, n = self._token()
        cur = self.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.Left, QTextCursor.MoveMode.KeepAnchor, n)
        cur.insertText(text if text.endswith(":") else text + " ")
        self.setTextCursor(cur)
        if text.endswith(":"):
            QTimer.singleShot(0, self._complete)

    def _complete(self):
        tok, _n = self._token()
        if not tok:
            self.completer.popup().hide()
            return
        items = self.panel.mention_items(tok)
        self.model.setStringList(items)
        self.completer.setCompletionPrefix(tok)
        if self.completer.completionCount() == 0:
            self.completer.popup().hide()
            return
        r = self.cursorRect()
        r.setWidth(max(320, self.completer.popup().sizeHintForColumn(0) + 30))
        self.completer.complete(r)

    def keyPressEvent(self, e):
        popup = self.completer.popup()
        if popup.isVisible() and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab, Qt.Key.Key_Escape,
                                             Qt.Key.Key_Up, Qt.Key.Key_Down):
            if e.key() == Qt.Key.Key_Escape:
                popup.hide()
                return
            if e.key() in (Qt.Key.Key_Tab,):
                idx = popup.currentIndex()
                if not idx.isValid():
                    idx = self.completer.completionModel().index(0, 0)
                self._insert_completion(idx.data())
                popup.hide()
                return
            e.ignore()
            return
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (e.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.submit.emit()
            return
        if e.key() == Qt.Key.Key_Up and not self.toPlainText().strip() and self.panel.last_question():
            self.setPlainText(self.panel.last_question())
            self.moveCursor(QTextCursor.MoveOperation.End)
            return
        super().keyPressEvent(e)
        if e.text() == "@" or (self._token()[0] and e.text() and not e.text().isspace()) or \
                e.key() == Qt.Key.Key_Backspace and self._token()[0]:
            self._complete()
        elif e.text().isspace():
            popup.hide()
