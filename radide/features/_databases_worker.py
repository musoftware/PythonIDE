"""Background worker, busy bar and small helpers of the database tools (databases.py)."""
from __future__ import annotations

import threading
import time
import traceback
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QProgressBar, QPushButton, QStyle, QWidget
from PyQt6.QtGui import QBrush, QColor, QCursor, QFont, QSyntaxHighlighter, QTextCharFormat
from PyQt6.QtCore import QEventLoop, QObject, QRegularExpression, QTimer, Qt, pyqtSignal

from ..web_site import databases as D


ROLE = Qt.ItemDataRole.UserRole


NULL_BRUSH = QBrush(QColor("#9A9A9A"))


ERROR_COLOR = "#B00020"


def _role(w, name):
    from ..theme import role
    role(w, name)


def _std_icon(w, name):
    return w.style().standardIcon(getattr(QStyle.StandardPixmap, name))


def _role_clear(w):
    """Back to the normal text colour (undo _role)."""
    w.setProperty("radRole", None)
    st = w.style()
    if st is not None:
        st.unpolish(w)
        st.polish(w)


def _wait_cursor():
    class _W:
        def __enter__(self):
            QApplication.setOverrideCursor(QCursor(Qt.CursorShape.WaitCursor))

        def __exit__(self, *a):
            QApplication.restoreOverrideCursor()
    return _W()


# =============================================================================== background work
class Task:
    """One database job run by a ``DbWorker``: ``fn(session)`` in a worker thread; ``on_ok(value)`` or
    ``on_err(exception)`` on the UI thread afterwards."""

    def __init__(self, fn, on_ok=None, on_err=None, label: str = "Working"):
        self.fn, self.on_ok, self.on_err, self.label = fn, on_ok, on_err, label
        self.value = None
        self.error: BaseException | None = None
        self.done = False
        self.cancelled = False
        self.waiting = False                 # a caller blocks in call(wait=True): it runs the callbacks
        self.t0 = 0.0
        self.elapsed = 0.0
        self.loop: QEventLoop | None = None

    @property
    def ok(self) -> bool:
        return self.done and self.error is None

    @property
    def message(self) -> str:
        return "" if self.error is None else _task_error(self.error)


def _task_error(e: BaseException) -> str:
    """Text to show for an exception of a job."""
    if isinstance(e, (D.DatabaseError, OSError)):
        return str(e) or type(e).__name__
    return f"{type(e).__name__}: {e}"


class DbWorker(QObject):
    """Runs database jobs one at a time in a background thread, on its own adapter (``session``).

    * ``call(fn, on_ok, on_err, wait=False)`` - asynchronous: returns at once, callbacks run later on the
      UI thread (a job started while another runs is queued).
    * ``call(..., wait=True)`` - for code that needs the result: spins a local event loop until the job
      is done (the IDE keeps painting, timers tick, Cancel works) and returns the finished ``Task``.
    * ``cancel()`` stops the running statement (``Database.cancel``), ``shutdown()`` cancels and closes.

    The session is only ever used by one thread at a time; give each worker its own adapter
    (``db.clone()``) so a slow statement never blocks another tab or the tree.
    """
    busy_changed = pyqtSignal(bool)
    _finished = pyqtSignal(object)           # Task - emitted from the worker thread (queued to the UI)

    def __init__(self, session: D.Database | None, owns: bool = True, name: str = ""):
        super().__init__()
        self.session = session
        self.owns = owns                     # close the session on shutdown()
        self.name = name
        self.task: Task | None = None
        self.queue: list[Task] = []
        self.last: Task | None = None
        self._closing = False
        self._idle_loops: list[QEventLoop] = []
        self._finished.connect(self._on_finished)

    @property
    def busy(self) -> bool:
        return self.task is not None

    def call(self, fn, on_ok=None, on_err=None, wait: bool = True, label: str = "Working") -> Task:
        t = Task(fn, on_ok, on_err, label)
        if self._closing:
            t.error, t.done = D.DatabaseError("The connection is closed"), True
            if not wait:
                self._callbacks(t)
            return t
        t.waiting = wait
        if self.task is not None:
            if not wait:
                self.queue.append(t)
                return t
            self.wait_idle()
        self._start(t)
        if wait:
            if not t.done:
                t.loop = QEventLoop()
                t.loop.exec()
                t.loop = None
            self._callbacks(t, raise_errors=True)
        return t

    def _start(self, t: Task):
        self.task = t
        if self.session is not None:
            self.session.reset_cancel()
        t.t0 = time.perf_counter()
        self.busy_changed.emit(True)
        threading.Thread(target=self._work, args=(t,), name=f"radide-db-{self.name}", daemon=True).start()

    def _work(self, t: Task):                # worker thread
        try:
            t.value = t.fn(self.session)
        except BaseException as e:  # noqa: BLE001 - delivered to the UI thread
            t.error = e
        s = self.session
        t.cancelled = bool(s is not None and s.cancel_requested)
        t.elapsed = time.perf_counter() - t.t0
        if self._closing and self.owns and s is not None:
            s.close()                        # closed by the thread that used it
        try:
            self._finished.emit(t)
        except RuntimeError:                 # the worker was deleted meanwhile
            pass

    def _on_finished(self, t: Task):         # UI thread
        t.done = True
        self.task = None
        self.last = t
        if t.loop is not None:
            t.loop.quit()
        if not t.waiting:
            self._callbacks(t)
        if self.queue and not self._closing:
            self._start(self.queue.pop(0))
        else:
            for q in self.queue:             # closing: refuse what is still queued
                q.error, q.done = D.DatabaseError("The connection is closed"), True
                self._callbacks(q)
            self.queue.clear()
            for lp in self._idle_loops:
                lp.quit()
            self.busy_changed.emit(False)

    @staticmethod
    def _callbacks(t: Task, raise_errors: bool = False):
        cb = t.on_ok if t.error is None else t.on_err
        if cb is None:
            return
        arg = t.value if t.error is None else t.error
        if raise_errors:
            cb(arg)
            return
        try:
            cb(arg)
        except Exception:  # noqa: BLE001 - never kill the event loop from a callback
            traceback.print_exc()

    def wait_idle(self):
        """Block (with a local event loop) until no job is running or queued."""
        while self.task is not None:
            lp = QEventLoop()
            self._idle_loops.append(lp)
            try:
                lp.exec()
            finally:
                self._idle_loops.remove(lp)

    def cancel(self) -> str:
        self.queue_cancel()
        if self.task is None or self.session is None:
            return "idle"
        return self.session.cancel()

    def queue_cancel(self):
        for q in self.queue:
            q.error, q.done, q.cancelled = D.DatabaseError(D.CANCELLED), True, True
            self._callbacks(q)
        self.queue.clear()

    def shutdown(self, close: bool | None = None):
        """Cancel what runs, then close the session (now if idle, else in the worker thread when done)."""
        if close is not None:
            self.owns = close
        self._closing = True
        if self.task is not None:
            self.cancel()
        elif self.owns and self.session is not None:
            self.session.close()


class BusyBar(QWidget):
    """Busy indicator for one or more workers: moving bar + "Loading Products... 3.2 s" + Cancel.

    Hidden while idle; with ``keep_last`` it then shows how long the last job took."""

    def __init__(self, parent=None, keep_last: bool = False, delay: int = 150):
        super().__init__(parent)
        self.keep_last = keep_last
        self.delay = delay
        self.workers: list[DbWorker] = []
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setMaximumWidth(110)
        self.progress.setMaximumHeight(12)
        self.label = QLabel()
        _role(self.label, "muted")
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setToolTip("Stop the running statement")
        self.cancel_button.clicked.connect(self.cancel)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 6, 2)
        lay.addWidget(self.progress)
        lay.addWidget(self.label, 1)
        lay.addWidget(self.cancel_button)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self.setVisible(False)

    def attach(self, w: DbWorker) -> DbWorker:
        if w not in self.workers:
            self.workers.append(w)
            w.busy_changed.connect(self._changed)
        return w

    def detach(self, w: DbWorker):
        if w in self.workers:
            self.workers.remove(w)
            try:
                w.busy_changed.disconnect(self._changed)
            except (TypeError, RuntimeError):
                pass
            self._changed()

    def _running(self) -> DbWorker | None:
        return next((w for w in self.workers if w.busy), None)

    @property
    def busy(self) -> bool:
        return self._running() is not None

    def _changed(self, *_):
        if self.busy:
            self.progress.show()
            self.cancel_button.show()
            self.cancel_button.setEnabled(True)
            self._tick()
            if not self.timer.isActive():
                self.timer.start()
            if not self.isVisible():
                QTimer.singleShot(self.delay, self._show_if_busy)
            return
        self.timer.stop()
        last = max((w.last for w in self.workers if w.last is not None), key=lambda t: t.t0, default=None)
        if self.keep_last and last is not None:
            self.progress.hide()
            self.cancel_button.hide()
            what = "Cancelled after" if last.cancelled else ("Failed after" if last.error else "Done in")
            self.label.setText(f"{what} {_seconds(last.elapsed)}")
            self.show()
        else:
            self.hide()

    def _show_if_busy(self):
        if self.busy:
            self.show()

    def _tick(self):
        w = self._running()
        if w is None or w.task is None:
            return
        t = w.task
        more = sum(len(x.queue) for x in self.workers)
        extra = f"  (+{more} queued)" if more else ""
        state = "Cancelling" if w.session is not None and w.session.cancel_requested else t.label
        self.label.setText(f"{state}...  {_seconds(time.perf_counter() - t.t0)}{extra}")

    def cancel(self):
        for w in list(self.workers):
            if w.busy:
                w.cancel()
        self.cancel_button.setEnabled(False)
        self._tick()


def _seconds(s: float) -> str:
    if s < 60:
        return f"{s:.1f} s"
    m, s = divmod(int(s), 60)
    return f"{m}:{s:02d} min"


def run_in_thread(fn, label: str = "Working", bar: BusyBar | None = None):
    """Run ``fn()`` in a thread and return its value (raises its exception); the UI stays responsive."""
    w = DbWorker(None, owns=False, name="oneoff")
    if bar is not None:
        bar.attach(w)
    try:
        t = w.call(lambda _s: fn(), wait=True, label=label)
    finally:
        if bar is not None:
            bar.detach(w)
    if t.error is not None:
        raise t.error
    return t.value


# =============================================================================== SQL highlighter
SQL_KEYWORDS = """select from where and or not insert into values update set delete create table drop alter add
column primary key foreign references index unique view trigger begin commit rollback transaction join left right
inner outer full cross on group by order having limit offset as distinct union all exists in is null like between
case when then else end default autoincrement auto_increment integer int text real blob varchar char numeric
decimal boolean date datetime timestamp pragma explain with recursive returning if replace rename to cascade
asc desc count sum avg min max serial bigint double precision constraint check collate escape glob vacuum
analyze attach detach database schema show use""".split()


class SqlHighlighter(QSyntaxHighlighter):
    def __init__(self, doc):
        super().__init__(doc)

        from ..theme import current
        code = current()["code"]

        def fmt(color, bold=False, italic=False):
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:
                f.setFontWeight(QFont.Weight.Bold)
            f.setFontItalic(italic)
            return f
        self.rules = [
            (QRegularExpression(r"\b(" + "|".join(SQL_KEYWORDS) + r")\b",
                                QRegularExpression.PatternOption.CaseInsensitiveOption), fmt(code["keyword"], True)),
            (QRegularExpression(r"\b\d+(\.\d+)?\b"), fmt(code["number"])),
            (QRegularExpression(r"'([^']|'')*'"), fmt(code["string"])),
            (QRegularExpression(r"\"[^\"]*\"|`[^`]*`"), fmt(code["decorator"])),
            (QRegularExpression(r"--[^\n]*"), fmt(code["comment"], italic=True)),
        ]
        self.comment = fmt(code["comment"], italic=True)

    def highlightBlock(self, text):
        for rx, f in self.rules:
            it = rx.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self.setFormat(m.capturedStart(), m.capturedLength(), f)
        # /* ... */ across lines
        self.setCurrentBlockState(0)
        start = 0 if self.previousBlockState() == 1 else text.find("/*")
        while start >= 0:
            end = text.find("*/", start + 2 if self.previousBlockState() != 1 or start else 0)
            if end < 0:
                self.setCurrentBlockState(1)
                self.setFormat(start, len(text) - start, self.comment)
                break
            self.setFormat(start, end + 2 - start, self.comment)
            start = text.find("/*", end + 2)
