"""Helpers shared by the parts of the main window (app.py)."""
from __future__ import annotations

from PyQt6.QtCore import QTimer, Qt


def _dock_on_top(d) -> bool:
    """Is the tool window really visible (not hidden behind another tab of its group, not zero-sized)?"""
    return d.isVisible() and not d.visibleRegion().isEmpty()


def _show_tool_window(d) -> None:
    """View > <tool window> like Visual Studio: always show it, bring its tab to the front, focus it.
    An auto-hidden window (features/dock_autohide) slides out of its edge instead."""
    ah = getattr(d.parentWidget(), "autohide", None)
    if ah is not None and ah.is_auto_hidden(d):
        ah.show_dock(d)
        return
    d.show()
    if d.width() < 60 or d.height() < 60:          # collapsed to nothing by an old layout
        d.resize(max(d.width(), 280), max(d.height(), 220))
    if d.isFloating():
        from PyQt6.QtGui import QGuiApplication
        if not any(s.availableGeometry().intersects(d.frameGeometry()) for s in QGuiApplication.screens()):
            mw = d.parentWidget()
            c = (mw.frameGeometry().center() if mw is not None
                 else QGuiApplication.primaryScreen().availableGeometry().center())
            d.move(c.x() - d.width() // 2, c.y() - d.height() // 2)
    d.raise_()
    if d.isFloating():
        d.activateWindow()
    w = d.widget()
    if w is not None:
        w.setFocus(Qt.FocusReason.OtherFocusReason)


def _vs_view_menu(menu) -> None:
    """Every dock toggle action of the View menu (and its submenus, also those features add later):
    a click shows + raises the window instead of toggling (Qt's toggleViewAction hid a window that was
    'visible' but covered by another tab), and the check mark means 'really on screen'."""
    from PyQt6.QtWidgets import QDockWidget
    for a in menu.actions():
        if a.menu() is not None and a.menu() is not menu:
            _vs_view_menu(a.menu())
            continue
        d = a.parent()
        if not isinstance(d, QDockWidget) or a is not d.toggleViewAction():
            continue
        if not a.property("vsShow"):
            a.setProperty("vsShow", True)
            a.triggered.connect(lambda _c=False, d_=d: QTimer.singleShot(0, lambda: _show_tool_window(d_)))
        a.blockSignals(True)
        a.setChecked(_dock_on_top(d))
        a.blockSignals(False)
