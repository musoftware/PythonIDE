"""Code Graph: what each routine of a Mega Drive (68000) project does and how routines talk to each other.

* Right-click a source file in Solution Explorer > Graph, or Tools > Retro > Retro Development > Code Graph.
* Routine view: callers left, what it calls right; below, the variables it reads (left) and changes (right).
  Boxes are coloured by their main job (video, pad, objects, jump table ...).
* Variable view (click a variable): the routines that change it left, those that read it right - the way
  routines pass information to each other.
* The panel explains the selected routine from its code (radide/retro/dev/codeinfo.py); Ask AI puts the code
  and these facts into the AI Chat box (nothing is sent until you press Send).
* Variable and object field names come from hints.json ("variables", "fields").
"""
from __future__ import annotations

import html
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QCompleter, QFileDialog, QGraphicsRectItem, QGraphicsScene,
                             QGraphicsView, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QSplitter,
                             QTextBrowser, QVBoxLayout, QWidget)

from ..retro.dev import callgraph, codeinfo

BOX_W, BOX_H, GAP_X, GAP_Y = 240, 46, 120, 14
VAR_W, VAR_H = 210, 34
MAX_VARIABLES = 10
START = ("MainLoop", "Reset")
COLOURS = {"video": "#DCEBFF", "input": "#DFF5E1", "sound": "#F3E1FF", "dispatch": "#FFE3C2", "objects": "#FFF4B8",
           "memory": "#F2F2F2", "logic": "#FFFFFF"}


def _tr(text: str) -> str:
    try:
        from .. import i18n
        return i18n.tr(text)
    except Exception:  # noqa: BLE001
        return text


class _Box(QGraphicsRectItem):
    def __init__(self, view: "_View", key: str, title: str, note: str, colour: str, middle=False, small=False):
        super().__init__(0, 0, VAR_W if small else BOX_W, VAR_H if small else BOX_H)
        self.view, self.key, self.title, self.note = view, key, title, note
        self.middle, self.small = middle, small
        self.setBrush(QBrush(QColor("#2F72D6" if middle else colour)))
        self.setPen(QPen(QColor("#1B3C8C" if middle else "#707070"), 1.4))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{title}\n{note}".strip())

    def paint(self, painter, option, widget=None):
        if self.small:                                      # a variable: a rounded shape
            painter.setPen(self.pen())
            painter.setBrush(self.brush())
            painter.drawRoundedRect(self.rect(), 16, 16)
        else:
            super().paint(painter, option, widget)
        width = self.rect().width()
        painter.setPen(QColor("white" if self.middle else "black"))
        font = QFont(painter.font())
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRectF(6, 2, width - 12, 18 if self.note else self.rect().height() - 4),
                         Qt.AlignmentFlag.AlignCenter, self.title)
        if self.note:
            font.setBold(False)
            font.setPointSizeF(max(7.0, font.pointSizeF() - 1.5))
            painter.setFont(font)
            text = painter.fontMetrics().elidedText(self.note, Qt.TextElideMode.ElideRight, int(width) - 14)
            painter.drawText(QRectF(6, self.rect().height() - 21, width - 12, 19), Qt.AlignmentFlag.AlignCenter,
                             text)

    def mousePressEvent(self, event):  # noqa: N802 - Qt
        if event.button() == Qt.MouseButton.LeftButton:
            self.view.picked.emit(self.key)
            event.accept()


class _View(QGraphicsView):
    picked = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QColor("white"))

    def wheelEvent(self, event):  # noqa: N802
        f = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        if 0.15 < self.transform().m11() * f < 4:
            self.scale(f, f)


class CodeGraph(QWidget):
    def __init__(self, win, source: Path):
        super().__init__()
        self.win, self.source = win, source
        self.analysis: codeinfo.Analysis | None = None
        self.boxes: dict[str, _Box] = {}
        self.history: list[str] = []
        self.root = ""                                      # a routine name, or "v:<hex address>"
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.back = QPushButton(_tr("Back"))
        self.back.clicked.connect(self.go_back)
        bar.addWidget(self.back)
        bar.addWidget(QLabel(_tr("Routine:")))
        self.search = QComboBox()
        self.search.setEditable(True)
        self.search.setMinimumWidth(220)
        self.search.setAccessibleName(_tr("Routine:"))
        self.search.textActivated.connect(self.show_routine)
        bar.addWidget(self.search)
        bar.addWidget(QLabel(_tr("Levels:")))
        self.depth = QSpinBox()
        self.depth.setRange(1, 4)
        self.depth.setValue(1)
        self.depth.valueChanged.connect(lambda _v: self.draw())
        bar.addWidget(self.depth)
        self.data = QCheckBox(_tr("Show variables"))
        self.data.setChecked(True)
        self.data.toggled.connect(lambda _on: self.draw())
        bar.addWidget(self.data)
        for title, slot in (("Open Code", self.open_code), ("Ask AI", self.ask_ai), ("Reload", self.load),
                            ("Save Picture...", self.save)):
            b = QPushButton(_tr(title))
            b.clicked.connect(lambda _c=False, slot=slot: slot())
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.view = _View()
        self.view.picked.connect(self._picked)
        split.addWidget(self.view)
        self.panel = QTextBrowser()
        self.panel.setOpenLinks(False)
        self.panel.setAccessibleName(_tr("Explanation"))
        self.panel.anchorClicked.connect(self._link)
        split.addWidget(self.panel)
        split.setStretchFactor(0, 3)
        split.setSizes([760, 380])
        lay.addWidget(split, 1)
        self.load()

    # ------------------------------------------------------------ data
    @property
    def routines(self) -> dict:
        return self.analysis.routines if self.analysis else {}

    def load(self) -> None:
        from .. import progress

        def work(_r):
            text = self.source.read_text(encoding="utf-8", errors="replace")
            return codeinfo.analyze(text, *codeinfo.load_names(self.source.parent / "hints.json"))
        self.analysis = progress.run_blocking(self.win, _tr("Code Graph"), work)
        named = sorted(self.routines, key=lambda n: (not self.routines[n].comment, n))
        self.search.blockSignals(True)
        self.search.clear()
        self.search.addItems(named)
        completer = QCompleter(named, self.search)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.activated[str].connect(self.show_routine)
        self.search.setCompleter(completer)
        self.search.blockSignals(False)
        if self.root not in self.routines and not self.root.startswith("v:"):
            self.root = next((n for n in START if n in self.routines), named[0] if named else "")
        self.draw()

    def show_routine(self, name: str) -> bool:
        name = name.strip()
        if name not in self.routines:
            return False
        self._go(name)
        return True

    def show_variable(self, address: int) -> None:
        self._go(f"v:{address:06X}")

    def _go(self, root: str) -> None:
        if self.root and self.root != root:
            self.history.append(self.root)
        self.root = root
        self.draw()

    def go_back(self) -> None:
        if self.history:
            self.root = self.history.pop()
            self.draw()

    def _picked(self, key: str) -> None:
        if key == self.root:
            self.open_code()
        elif key.startswith("v:"):
            self._go(key)
        else:
            self.show_routine(key)

    def _link(self, url: QUrl) -> None:
        self._picked(url.toString().removeprefix("r:"))

    def open_code(self):
        """Go to the routine in the source."""
        r = self.routines.get(self.root)
        return self.win.open_file(self.source, r.line) if r else None

    def ask_ai(self):
        """The routine and the facts about it into the AI Chat box; the user presses Send."""
        if self.root not in self.routines:
            return None
        from .ai_chat import ask
        return ask(self.win, codeinfo.question(self.analysis, self.root))

    # ------------------------------------------------------------ picture
    def _box(self, key: str, x: float, y: float, middle=False) -> _Box:
        a = self.analysis
        if key.startswith("v:"):
            address = int(key[2:], 16)
            name, note = a.names.get(address, (f"${address:06X}", ""))
            box = _Box(self.view, key, name, note, "#E9F7FF", middle, small=True)
        else:
            r = a.routines[key]
            kind = codeinfo.kind(a, key)
            box = _Box(self.view, key, key, r.comment or codeinfo.KIND_TEXT[kind], COLOURS[kind], middle)
        box.setPos(x, y)
        box.setZValue(1)
        self.view.scene().addItem(box)
        self.boxes.setdefault(key, box)
        return box

    def _column(self, keys: list[str], x: float, height: float, hidden: int = 0) -> list[_Box]:
        step = (VAR_H if keys and keys[0].startswith("v:") else BOX_H) + GAP_Y
        top = height / 2 - len(keys) * step / 2
        out = [self._box(k, x, top + i * step) for i, k in enumerate(keys)]
        if hidden:
            self.view.scene().addText(f"+ {hidden} ...").setPos(x, top + len(keys) * step)
        return out

    def draw(self) -> None:
        scene = self.view.scene()
        scene.clear()
        self.boxes = {}
        self.back.setEnabled(bool(self.history))
        if self.root.startswith("v:"):
            self._draw_variable(int(self.root[2:], 16))
        elif self.root in self.routines:
            self._draw_routine(self.root)
        else:
            self.panel.setHtml(_tr("No routines found in this file."))
            return
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-40, -40, 40, 40))
        self.view.resetTransform()
        self.view.centerOn(self.boxes[self.root])

    def _draw_routine(self, name: str) -> None:
        a = self.analysis
        columns, hidden = callgraph.neighbourhood(a.routines, name, self.depth.value(), limit=14)
        height = max(len(v) for v in columns.values()) * (BOX_H + GAP_Y)
        for column, names in columns.items():
            if column:
                self._column(names, column * (BOX_W + GAP_X), height, hidden.get(column, 0))
        root = self._box(name, 0, height / 2 - BOX_H / 2, middle=True)
        for column, names in columns.items():
            for other in names:
                for target, kind in a.routines[other].calls.items():
                    end, start = self.boxes.get(target), self.boxes[other]
                    if end is not None and (end.x() > start.x() or end is root):
                        self._arrow(start, end, {"call": "#2F72D6", "jump": "#C27C0E", "next": "#9A9A9A"}[kind],
                                    kind == "next")
        if self.data.isChecked():
            info = a.info[name]
            bottom = max((b.y() + b.rect().height() for b in self.boxes.values()), default=0) + 60
            for title, values, x, colour, outward in (
                    ("بيقرأ ⟵", info.reads, -(VAR_W + 60), "#2E9E4F", False),
                    ("⟶ بيغيّر", info.writes, BOX_W + 60 - 30, "#D13438", True)):
                shown = sorted(values, key=lambda v: (v not in a.names, -values[v], v))[:MAX_VARIABLES]
                if not shown:
                    continue
                scene = self.view.scene()
                scene.addText(title + (f"  (+{len(values) - len(shown)})" if len(values) > len(shown) else "")) \
                    .setPos(x, bottom - 26)
                for i, v in enumerate(shown):
                    box = self._box(f"v:{v:06X}", x, bottom + i * (VAR_H + 8))
                    if outward:
                        self._arrow(root, box, colour, down=True)
                    else:
                        self._arrow(box, root, colour, up=True)
        self._explain_routine(name)

    def _draw_variable(self, address: int) -> None:
        a = self.analysis
        writers, readers = a.users(address)
        height = max(len(writers[:16]), len(readers[:16]), 1) * (BOX_H + GAP_Y)
        left = self._column(writers[:16], -(BOX_W + GAP_X), height, max(0, len(writers) - 16))
        right = self._column(readers[:16], VAR_W + GAP_X, height, max(0, len(readers) - 16))
        root = self._box(f"v:{address:06X}", 0, height / 2 - VAR_H / 2, middle=True)
        for box in left:
            self._arrow(box, root, "#D13438")
        for box in right:
            self._arrow(root, box, "#2E9E4F")
        self.view.scene().addText("اللي بيغيّروه").setPos(-(BOX_W + GAP_X), -34)
        self.view.scene().addText("اللي بيقروه").setPos(VAR_W + GAP_X, -34)
        name, note = a.names.get(address, (f"${address:06X}", ""))

        def links(names):
            return "".join(f"<li>{self._anchor(n)}</li>" for n in names[:60]) or "<li>-</li>"
        self.panel.setHtml(f"<div dir='rtl'><h3>{html.escape(name)} &nbsp; ${address:06X}</h3><p>{html.escape(note)}"
                           f"</p><p><b>اللي بيغيّروه ({len(writers)}):</b></p><ul>{links(writers)}</ul>"
                           f"<p><b>اللي بيقروه ({len(readers)}):</b></p><ul>{links(readers)}</ul></div>")

    def _anchor(self, name: str) -> str:
        note = self.analysis.routines[name].comment
        return f"<a href='r:{name}'>{name}</a>" + (f" - {html.escape(note)}" if note else "")

    def _explain_routine(self, name: str) -> None:
        a = self.analysis
        r, info = a.routines[name], a.info[name]
        parts = [f"<div dir='rtl'><h3>{name} &nbsp; ${r.address}</h3>"]
        if r.comment:
            parts.append(f"<p><b>{html.escape(r.comment)}</b></p>")
        parts.append("<ul>" + "".join(f"<li>{html.escape(s)}</li>" for s in codeinfo.describe(a, name)) + "</ul>")
        for title, values in (("المتغيرات", sorted(set(info.reads) | set(info.writes))),):
            if values:
                rows = "".join(f"<li><a href='v:{v:06X}'>{html.escape(a.variable(v))}</a> "
                               f"{'يقرأ' if v in info.reads else ''} {'يغيّر' if v in info.writes else ''}</li>"
                               for v in values[:40])
                parts.append(f"<p><b>{title}:</b></p><ul>{rows}</ul>")
        if r.calls:
            parts.append("<p><b>بينادي:</b></p><ul>" +
                         "".join(f"<li>{self._anchor(n)}</li>" for n in r.calls) + "</ul>")
        parts.append("</div><p><b>الكود:</b></p><pre dir='ltr'>" + html.escape(a.code(name, 60)) + "</pre>")
        self.panel.setHtml("".join(parts))
        self.search.setCurrentText(name)

    def _arrow(self, start: _Box, end: _Box, colour: str, dashed=False, down=False, up=False) -> None:
        a = QPointF(start.x() + start.rect().width(), start.y() + start.rect().height() / 2)
        b = QPointF(end.x(), end.y() + end.rect().height() / 2)
        if down:                                            # from the bottom of the routine into a variable
            a = QPointF(start.x() + BOX_W * 0.75, start.y() + BOX_H)
        if up:                                              # from a variable into the bottom of the routine
            b = QPointF(end.x() + BOX_W * 0.25, end.y() + BOX_H)
        path = QPainterPath(a)
        if up:
            path.cubicTo(a + QPointF(60, 0), b + QPointF(0, 70), b)
        elif down:
            path.cubicTo(a + QPointF(0, 70), b - QPointF(60, 0), b)
        else:
            path.cubicTo(a + QPointF(GAP_X / 2, 0), b - QPointF(GAP_X / 2, 0), b)
        pen = QPen(QColor(colour), 1.3)
        if dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
        scene = self.view.scene()
        scene.addPath(path, pen)
        head = [b, b + QPointF(-5, 9), b + QPointF(5, 9)] if up else [b, b + QPointF(-9, -5), b + QPointF(-9, 5)]
        scene.addPolygon(QPolygonF(head), QPen(QColor(colour)), QBrush(QColor(colour)))

    def picture(self) -> QImage:
        scene = self.view.scene()
        rect = scene.sceneRect()
        scale = min(1.0, 8000 / max(rect.width(), rect.height(), 1))
        img = QImage(int(rect.width() * scale), int(rect.height() * scale), QImage.Format.Format_ARGB32)
        img.fill(QColor("white"))
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        scene.render(painter)
        painter.end()
        return img

    def save(self, path: str = "") -> bool:
        if not path:
            suggested = self.source.parent / f"graph_{self.root.replace(':', '_')}.png"
            path, _ = QFileDialog.getSaveFileName(self, _tr("Save Picture..."), str(suggested), "PNG (*.png)")
        return bool(path) and self.picture().save(path)


# ============================================================================ window glue
def _project_source(win) -> Path | None:
    project = getattr(win, "project", None)
    s = ((getattr(project, "extra", {}) or {}).get("retro") or {}) if project is not None else {}
    if s.get("system") != "genesis":
        return None
    p = Path(project.folder) / s.get("main", "main.asm")
    return p if p.is_file() else None


def show_graph(win, routine: str = "") -> CodeGraph | None:
    source = _project_source(win)
    if source is None:
        QMessageBox.information(win, _tr("Code Graph"), _tr("Open a Mega Drive project first."))
        return None
    for i in range(win.tabs.count()):
        w = win.tabs.widget(i)
        if isinstance(w, CodeGraph) and w.source == source:
            win.tabs.setCurrentIndex(i)
            break
    else:
        w = CodeGraph(win, source)
        win._show_tab(w, _tr("Code Graph"))
    if routine:
        w.show_routine(routine)
    return w


def menu_hook(win, item, m) -> None:
    """Solution Explorer: "Graph" on the source files of a Mega Drive project."""
    if item is None or _project_source(win) is None:
        return
    name = item.text(0).split("  ")[0].strip()
    if not name.lower().endswith((".asm", ".c")):
        return
    m.addSeparator()
    m.addAction("Graph", lambda: show_graph(win))


def install(win) -> None:
    from . import solution_ui
    solution_ui.MENU_HOOKS.append(lambda w, item, m: menu_hook(w, item, m) if w is win else None)
    try:
        from ..retro.menu import section
        menu = section(win, "Retro &Development")
    except Exception:  # noqa: BLE001
        menu = None
    if menu is not None:
        a = menu.addAction("Code Graph")
        a.setStatusTip("A picture of which routine calls which in a Mega Drive project")
        a.triggered.connect(lambda: show_graph(win))
        win.a_retro_graph = a
