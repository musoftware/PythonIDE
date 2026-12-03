"""Code Graph: a picture of which routine calls which, for Mega Drive (68000) projects.

* Right-click a source file in Solution Explorer > Graph, or Tools > Retro > Retro Development > Code Graph.
* The routine in the middle; its callers on the left, what it calls on the right (1 - 4 levels).
* Click a box to move it to the middle, click the middle box (or Open Code) to go to it in the source,
  type a name to find a routine, the mouse wheel zooms, drag to move, Save Picture writes a PNG.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import (QComboBox, QCompleter, QFileDialog, QGraphicsRectItem, QGraphicsScene, QGraphicsView,
                             QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from ..retro.dev import callgraph

BOX_W, BOX_H, GAP_X, GAP_Y = 230, 46, 110, 14
START = ("MainLoop", "Reset")


def _tr(text: str) -> str:
    try:
        from .. import i18n
        return i18n.tr(text)
    except Exception:  # noqa: BLE001
        return text


class _Box(QGraphicsRectItem):
    def __init__(self, view: "_View", routine, middle: bool):
        super().__init__(0, 0, BOX_W, BOX_H)
        self.view, self.name = view, routine.name
        self.setBrush(QBrush(QColor("#2F72D6" if middle else "#FFF8DC" if routine.comment else "#F2F2F2")))
        self.setPen(QPen(QColor("#1B3C8C" if middle else "#707070"), 1.4))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{routine.name}  ${routine.address}\n{routine.comment}".strip())
        self.title = routine.name
        self.note = routine.comment or f"${routine.address}"
        self.middle = middle

    def paint(self, painter, option, widget=None):
        super().paint(painter, option, widget)
        painter.setPen(QColor("white" if self.middle else "black"))
        font = QFont(painter.font())
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRectF(6, 3, BOX_W - 12, 20), Qt.AlignmentFlag.AlignCenter, self.title)
        font.setBold(False)
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1))
        painter.setFont(font)
        text = painter.fontMetrics().elidedText(self.note, Qt.TextElideMode.ElideRight, BOX_W - 12)
        painter.drawText(QRectF(6, 23, BOX_W - 12, 20), Qt.AlignmentFlag.AlignCenter, text)

    def mousePressEvent(self, event):  # noqa: N802 - Qt
        if event.button() == Qt.MouseButton.LeftButton:
            self.view.picked.emit(self.name)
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
        self.routines: dict = {}
        self.boxes: dict[str, _Box] = {}
        self.history: list[str] = []
        self.root = ""
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.back = QPushButton(_tr("Back"))
        self.back.clicked.connect(self.go_back)
        bar.addWidget(self.back)
        bar.addWidget(QLabel(_tr("Routine:")))
        self.search = QComboBox()
        self.search.setEditable(True)
        self.search.setMinimumWidth(240)
        self.search.setAccessibleName(_tr("Routine:"))
        self.search.textActivated.connect(self.show_routine)
        bar.addWidget(self.search)
        bar.addWidget(QLabel(_tr("Levels:")))
        self.depth = QSpinBox()
        self.depth.setRange(1, 4)
        self.depth.setValue(2)
        self.depth.valueChanged.connect(lambda _v: self.draw())
        bar.addWidget(self.depth)
        for title, slot in (("Open Code", self.open_code), ("Reload", self.load), ("Save Picture...", self.save)):
            b = QPushButton(_tr(title))
            b.clicked.connect(lambda _c=False, slot=slot: slot())
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.info)
        self.view = _View()
        self.view.picked.connect(self._picked)
        lay.addWidget(self.view, 1)
        self.load()

    # ------------------------------------------------------------ data
    def load(self) -> None:
        from .. import progress
        text = progress.run_blocking(self.win, _tr("Code Graph"),
                                     lambda _r: self.source.read_text(encoding="utf-8", errors="replace"))
        self.routines = progress.run_blocking(self.win, _tr("Code Graph"), lambda _r: callgraph.parse(text))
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
        if self.root not in self.routines:
            self.root = next((n for n in START if n in self.routines), named[0] if named else "")
        self.draw()

    def show_routine(self, name: str) -> bool:
        name = name.strip()
        if name not in self.routines:
            return False
        if self.root and self.root != name:
            self.history.append(self.root)
        self.root = name
        self.draw()
        return True

    def go_back(self) -> None:
        if self.history:
            self.root = self.history.pop()
            self.draw()

    def _picked(self, name: str) -> None:
        if name == self.root:
            self.open_code()
        else:
            self.show_routine(name)

    def open_code(self):
        """Go to the routine in the source."""
        r = self.routines.get(self.root)
        return self.win.open_file(self.source, r.line) if r else None

    # ------------------------------------------------------------ picture
    def draw(self) -> None:
        scene = self.view.scene()
        scene.clear()
        self.boxes = {}
        self.back.setEnabled(bool(self.history))
        if self.root not in self.routines:
            self.info.setText(_tr("No routines found in this file."))
            return
        columns, hidden = callgraph.neighbourhood(self.routines, self.root, self.depth.value())
        tallest = max(len(v) for v in columns.values())
        for column, names in columns.items():
            top = (tallest - len(names)) * (BOX_H + GAP_Y) / 2
            for i, name in enumerate(names):
                box = _Box(self.view, self.routines[name], column == 0)
                box.setPos(column * (BOX_W + GAP_X), top + i * (BOX_H + GAP_Y))
                box.setZValue(1)
                scene.addItem(box)
                self.boxes[name] = box
            if hidden.get(column):
                more = scene.addText(f"+ {hidden[column]} ...")
                more.setPos(column * (BOX_W + GAP_X), top + len(names) * (BOX_H + GAP_Y))
        for column, names in columns.items():
            for name in names:
                for target, kind in self.routines[name].calls.items():
                    end = self.boxes.get(target)
                    start = self.boxes[name]
                    if end is not None and (end.x() > start.x() or target == self.root):
                        self._arrow(start, end, kind)
        r = self.routines[self.root]
        called = ", ".join(sorted(r.calls)) or "-"
        self.info.setText(f"<b>{r.name}</b> &nbsp; ${r.address} &nbsp; {r.comment}<br>"
                          f"{_tr('Calls')}: {len(r.calls)} &nbsp; <span style='color:#606060'>{called[:300]}</span>")
        self.search.setCurrentText(self.root)
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-40, -40, 40, 40))
        self.view.resetTransform()
        self.view.centerOn(self.boxes[self.root])

    def _arrow(self, start: _Box, end: _Box, kind: str) -> None:
        a = QPointF(start.x() + BOX_W, start.y() + BOX_H / 2)
        b = QPointF(end.x(), end.y() + BOX_H / 2)
        path = QPainterPath(a)
        path.cubicTo(a + QPointF(GAP_X / 2, 0), b - QPointF(GAP_X / 2, 0), b)
        colour = QColor({"call": "#2F72D6", "jump": "#C27C0E", "next": "#9A9A9A"}[kind])
        pen = QPen(colour, 1.3)
        if kind == "next":
            pen.setStyle(Qt.PenStyle.DashLine)
        scene = self.view.scene()
        scene.addPath(path, pen)
        scene.addPolygon(QPolygonF([b, b + QPointF(-9, -4), b + QPointF(-9, 4)]), QPen(colour), QBrush(colour))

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
            path, _ = QFileDialog.getSaveFileName(self, _tr("Save Picture..."),
                                                  str(self.source.parent / f"graph_{self.root}.png"), "PNG (*.png)")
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
