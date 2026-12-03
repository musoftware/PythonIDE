"""Generating forms and event handlers with AI (ai_editor.py)."""
from __future__ import annotations

import json
import keyword
import re
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)
from PyQt6.QtCore import Qt

from .. import ai, theme
from ._ai_editor_text import _fence, _log, _status, editor_path, get_cursor, get_selection, indent_of, ready, reindent, set_whole_text, strip_fences
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ai_editor import AIEditor


def clean_commit_message(text: str, partial: bool = False) -> str:
    t = (text or "").replace("\r\n", "\n")
    blocks = ai.extract_code_blocks(t)
    if blocks and not partial:
        t = blocks[0][1]
    t = re.sub(r"^\s*```[\w-]*\n?", "", t)
    t = re.sub(r"\n?```\s*$", "", t)
    t = re.sub(r"^\s*(here('| i)s|sure)[^\n]*:\s*\n", "", t, flags=re.I)
    t = re.sub(r"^\s*(commit message|message)\s*:\s*", "", t, flags=re.I)
    t = t.strip()
    ls = t.split("\n")
    if len(ls) > 1 and ls[1].strip():           # git wants a blank line after the summary
        ls.insert(1, "")
        t = "\n".join(ls)
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'`" and "\n" not in t:
        t = t[1:-1]
    return t if partial else t.strip()


# ============================================================================ form generation
def control_catalogue() -> str:
    from ..controls import CONTROL_TYPES
    rows = []
    for t in CONTROL_TYPES.values():
        if t.name == "ActiveX":
            continue
        extra = []
        for p in t.extra:
            s = p.name
            if p.choices:
                s += "=" + "|".join(str(c) for c in p.choices)
            elif p.kind in ("int", "bool"):
                s += f" ({p.kind})"
            extra.append(s)
        kind = "non-visual" if t.nonvisual else ("container" if t.container else "")
        rows.append(f"- {t.name}{' [' + kind + ']' if kind else ''}: {t.description}"
                    + (f" Props: {', '.join(extra)}." if extra else ""))
    return "\n".join(rows)


FORM_EXAMPLE = {
    "props": {"Text": "Login", "Width": 320, "Height": 180},
    "controls": [
        {"type": "Label", "props": {"Name": "lblUser", "Text": "User name:", "Left": 12, "Top": 16,
                                     "Width": 80, "Height": 17}},
        {"type": "TextBox", "props": {"Name": "txtUser", "Left": 100, "Top": 13, "Width": 190, "Height": 20}},
        {"type": "Button", "props": {"Name": "btnOK", "Text": "OK", "Left": 134, "Top": 100, "Width": 75,
                                      "Height": 23}},
        {"type": "MenuStrip", "props": {"Name": "MenuStrip1", "Items": [
            {"Text": "File", "Name": "mnuFile", "Items": [{"Text": "Exit", "Name": "mnuFileExit"}]}]}},
    ]}


def form_prompt(description: str, current_json: str = "") -> tuple[str, str]:
    from ..controls import COMMON_PROPS
    common = ", ".join(p.name for p in COMMON_PROPS)
    system = ("You design desktop forms (windows) for a Visual-Basic-like form designer. You reply with ONLY one "
              "JSON object in a ```json fenced block, no explanations.")
    user = ("Design a form as JSON with this shape:\n"
            '{"props": {"Text": <window title>, "Width": <px>, "Height": <px>}, '
            '"controls": [{"type": <control type>, "props": {...}}, ...]}\n\n'
            f"Control types you can use:\n{control_catalogue()}\n\n"
            f"Common props of visual controls: {common}. Left/Top/Width/Height are pixels; Left/Top are relative "
            "to the container named in \"Parent\" (\"\" = the form). Children of a GroupBox start at Top >= 20.\n"
            "Rules: give every control a meaningful unique Name with a VB prefix (lbl, txt, btn, chk, opt, lst, cbo, "
            "grp, pnl, ...); put a Label before every input; align controls on a grid with 8-12 px gaps; make the "
            "form just big enough for its controls (the title bar is not part of Height; leave 40 px at the bottom "
            "when there is a StatusBar); a MenuStrip needs about 24 px at the top, so start the controls at "
            "Top >= 32 when there is a menu. List props (Items, Columns, Rows, TabPages, Nodes) are strings "
            "separated by ';'. Menu Items are nested objects with Text, Name and optional Items.\n\n"
            f"Example:\n```json\n{json.dumps(FORM_EXAMPLE, ensure_ascii=False)}\n```\n\n")
    if current_json:
        user += ("The current form. Change ONLY what the request asks for: keep every control, its type, its Name "
                 "and all its properties unless the request says otherwise (to arrange / align controls change only "
                 f"Left, Top, Width, Height):\n```json\n{current_json}\n```\n\n")
    user += f"The form to design:\n{description.strip()}"
    return system, user


def _loads_lenient(text: str):
    blocks = ai.extract_code_blocks(text)
    cands = [b[1] for b in blocks if b[1].lstrip().startswith(("{", "["))] or [text]
    for c in cands:
        for attempt in range(3):
            s = c
            if attempt >= 1:
                s = re.sub(r"(?m)^\s*//.*$", "", s)
                s = re.sub(r",\s*([}\]])", r"\1", s)
            if attempt == 2:
                a, b = s.find("{"), s.rfind("}")
                if a < 0 or b <= a:
                    break
                s = s[a:b + 1]
            try:
                return json.loads(s)
            except ValueError:
                continue
    raise ValueError("The AI answer does not contain valid JSON.")


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _ident(name, fallback: str) -> str:
    s = re.sub(r"\W", "", str(name or ""), flags=re.ASCII)
    if not s or not _IDENT.match(s) or keyword.iskeyword(s):
        return fallback
    return s


def _coerce(pdef, value, warnings, where):
    kind = pdef.kind
    try:
        if kind == "int":
            return int(round(float(value)))
        if kind == "bool":
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)
        if kind == "enum":
            for c in pdef.choices:
                if str(c).lower() == str(value).lower():
                    return c
            warnings.append(f"{where}: {pdef.name}={value!r} is not one of {', '.join(map(str, pdef.choices))}")
            return pdef.default
        if kind == "list":
            if isinstance(value, (list, tuple)):
                return ";".join(str(v) for v in value)
            return str(value)
        if kind == "menu":
            return value if isinstance(value, list) else pdef.default
        if kind in ("str", "color", "file", "font"):
            return "" if value is None else str(value)
    except (TypeError, ValueError):
        warnings.append(f"{where}: bad value for {pdef.name}: {value!r}")
        return pdef.default
    return value


def sanitize_form(data, name: str):
    """AI JSON -> a valid radide.model.Form (+ warnings).  Unknown types / props are dropped,
    names made unique identifiers, values coerced, parents checked, then round-tripped."""
    from ..controls import CONTROL_TYPES, FORM_PROPS
    from ..model import Control, Form
    warnings: list[str] = []
    if isinstance(data, list):
        data = {"controls": data}
    if not isinstance(data, dict):
        raise ValueError("The AI answer is not a JSON object.")
    if "form" in data and isinstance(data["form"], dict) and "controls" not in data:
        data = data["form"]
    form = Form()
    props = data.get("props") if isinstance(data.get("props"), dict) else \
        {k: v for k, v in data.items() if k in FORM_PROPS}
    for k, v in (props or {}).items():
        pdef = FORM_PROPS.get(k)
        if pdef is None:
            continue
        form.props[k] = _coerce(pdef, v, warnings, "Form")
    form.props["Name"] = name
    form.props["Width"] = max(120, min(int(form.props.get("Width") or 400), 2400))
    form.props["Height"] = max(80, min(int(form.props.get("Height") or 300), 1600))
    if not str(form.props.get("Text") or "").strip():
        form.props["Text"] = name
    types_ci = {k.lower(): k for k in CONTROL_TYPES}
    aliases = {"textfield": "TextBox", "entry": "TextBox", "edit": "TextBox", "checkbutton": "CheckBox",
               "radio": "RadioButton", "combobox": "ComboBox", "dropdown": "ComboBox", "listview": "ListView",
               "grid": "DataGridView", "datagrid": "DataGridView", "statusstrip": "StatusBar", "menu": "MenuStrip",
               "menubar": "MenuStrip", "toolbar": "ToolStrip", "frame": "GroupBox", "image": "PictureBox",
               "slider": "TrackBar", "spinbox": "NumericUpDown", "progress": "ProgressBar", "tabs": "TabControl",
               "tree": "TreeView", "datepicker": "DateTimePicker", "link": "LinkLabel"}
    taken: set[str] = {name.lower()}
    pending = []
    for i, raw in enumerate(data.get("controls") or []):
        if not isinstance(raw, dict):
            continue
        tname = str(raw.get("type") or raw.get("Type") or "")
        t = types_ci.get(tname.lower()) or aliases.get(tname.lower())
        if t is None or t == "ActiveX":
            warnings.append(f"control {i + 1}: unknown type {tname!r} - skipped")
            continue
        ctype = CONTROL_TYPES[t]
        rp = raw.get("props") if isinstance(raw.get("props"), dict) else \
            {k: v for k, v in raw.items() if k not in ("type", "Type")}
        cname = _ident(rp.get("Name"), "")
        if not cname or cname.lower() in taken:
            if cname:
                warnings.append(f"{cname}: duplicate name - renamed")
            cname = form.unique_name(ctype.prefix, taken)
        taken.add(cname.lower())
        props = ctype.default_props(cname)
        defs = {p.name: p for p in ctype.prop_defs()}
        for k, v in rp.items():
            if k in ("Name",):
                continue
            if k == "Parent":
                props["Parent"] = str(v or "")
                continue
            pdef = defs.get(k)
            if pdef is None:
                continue
            props[k] = _coerce(pdef, v, warnings, cname)
        if t in ("MenuStrip", "ToolStrip"):
            props["Items"] = _menu_items(props.get("Items"), taken)
        pending.append(Control(t, props))
    names = {c.name: c for c in pending}
    for c in pending:
        if c.ctype.nonvisual:
            for k in ("Left", "Top", "Width", "Height", "Parent"):
                if k in c.props and k not in {p.name for p in c.ctype.prop_defs()}:
                    c.props.pop(k, None)
            c.props["Parent"] = ""
            continue
        par = c.props.get("Parent") or ""
        if par and (par not in names or not names[par].ctype.container or par == c.name):
            warnings.append(f"{c.name}: parent {par!r} is not a container - put on the form")
            c.props["Parent"] = ""
        for k, lo in (("Left", 0), ("Top", 0), ("Width", 1), ("Height", 1)):
            try:
                c.props[k] = max(lo, int(c.props.get(k, lo)))
            except (TypeError, ValueError):
                c.props[k] = lo
    for c in pending:
        if c.type == "StatusBar" and c.props.get("Dock") in (None, "", "None"):
            c.props["Dock"] = "Bottom"           # a status line belongs at the bottom
    form.controls = pending
    form.ordered()                       # breaks parent cycles (orphans go to the form)
    _break_cycles(form)
    # make the form big enough for its (undocked, top-level) controls
    right = bottom = 0
    for c in form.visual():
        if c.parent or c.props.get("Dock") not in (None, "", "None"):
            continue
        right = max(right, int(c.props["Left"]) + int(c.props["Width"]))
        bottom = max(bottom, int(c.props["Top"]) + int(c.props["Height"]))
    extra = 22 if any(c.type == "StatusBar" for c in form.visual()) else 0
    if right + 12 > form.props["Width"]:
        warnings.append(f"form widened to {right + 12} px to fit its controls")
        form.props["Width"] = right + 12
    if bottom + 12 + extra > form.props["Height"]:
        warnings.append(f"form made taller ({bottom + 12 + extra} px) to fit its controls")
        form.props["Height"] = bottom + 12 + extra
    final = Form.from_dict(json.loads(json.dumps(form.to_dict())))
    if not final.controls:
        warnings.append("the form has no controls")
    return final, warnings


def _break_cycles(form):
    for c in form.visual():
        seen, p = {c.name}, c.parent
        while p:
            if p in seen:
                c.props["Parent"] = ""
                break
            seen.add(p)
            par = form.find(p)
            p = par.parent if par is not None else ""


def _menu_items(items, taken: set[str], depth: int = 0) -> list:
    out = []
    if not isinstance(items, list) or depth > 4:
        return out
    for it in items:
        if isinstance(it, str):
            it = {"Text": it}
        if not isinstance(it, dict):
            continue
        text = str(it.get("Text") or "").strip()
        if not text:
            continue
        if text == "-":
            out.append({"Text": "-"})
            continue
        n = _ident(it.get("Name"), "")
        if not n or n.lower() in taken:
            base = "mnu" + (re.sub(r"\W", "", text.title(), flags=re.ASCII) or "Item")
            n, k = base, 2
            while n.lower() in taken:
                n, k = f"{base}{k}", k + 1
        taken.add(n.lower())
        d = {"Text": text, "Name": n}
        subs = _menu_items(it.get("Items"), taken, depth + 1)
        if subs:
            d["Items"] = subs
        out.append(d)
    return out


class GenerateFormDialog(QDialog):
    def __init__(self, ctl: AIEditor, replace_form: str | None = None):
        super().__init__(ctl.win)
        self.ctl, self.win, self.replace_form = ctl, ctl.win, replace_form
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Redesign Form with AI" if replace_form else "Generate Form with AI")
        self.resize(640, 560)
        self.job = None
        self.form = None
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Describe the window (any language - e.g. 'a login form with user name, "
                             "password, remember me and OK / Cancel'):"))
        self.desc = QPlainTextEdit()
        self.desc.setPlaceholderText("A customer form with name, phone, email, a notes box and Save / Close buttons")
        self.desc.setMaximumHeight(120)
        lay.addWidget(self.desc)
        row = QHBoxLayout()
        proj = self.win.project
        if replace_form:
            row.addWidget(QLabel(f"Form: <b>{replace_form}</b> (the change can be undone with Ctrl+Z)"))
            self.name = None
            self.lang = None
        else:
            row.addWidget(QLabel("Name:"))
            i = len(proj.forms) + 1
            while f"Form{i}" in proj.forms:
                i += 1
            self.name = QLineEdit(f"Form{i}")
            row.addWidget(self.name)
            row.addWidget(QLabel("Language:"))
            self.lang = QComboBox()
            from ..languages import all_plugins
            for p in sorted(all_plugins(), key=lambda p: p.display_name or p.id):
                if getattr(p, "kind", "") == "website" or not p.code_ext:
                    continue
                self.lang.addItem(p.display_name or p.id, p.id)
            self.lang.setCurrentIndex(max(0, self.lang.findData(proj.language)))
            row.addWidget(self.lang, 1)
        lay.addLayout(row)
        go = QHBoxLayout()
        self.b_gen = QPushButton("Generate")
        self.b_gen.setDefault(True)
        self.b_gen.clicked.connect(self.generate)
        go.addWidget(self.b_gen)
        self.status = QLabel()
        theme.role(self.status, "muted")
        self.status.setWordWrap(True)
        go.addWidget(self.status, 1)
        lay.addLayout(go)
        self.out = QListWidget()
        lay.addWidget(self.out, 1)
        # Redesign: the AI's form is MERGED into the current one; each kind of change can be (un)ticked
        self.cat_boxes = {}
        if replace_form:
            from PyQt6.QtWidgets import QCheckBox, QGridLayout
            from ..ai import form_merge as FM
            grid = QGridLayout()
            for i, cat in enumerate(FM.CATEGORIES):
                cb = QCheckBox(FM.CATEGORY_TITLES[cat])
                cb.setEnabled(False)
                cb.toggled.connect(self._cats_changed)
                grid.addWidget(cb, i // 3, i % 3)
                self.cat_boxes[cat] = cb
            lay.addLayout(grid)
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setFont(QFont("Consolas", 8))
        self.raw.setMaximumHeight(110)
        self.raw.setPlaceholderText("AI answer")
        lay.addWidget(self.raw)
        bb = QDialogButtonBox()
        self.b_ok = bb.addButton("Apply to Form" if replace_form else "Create Form",
                                 QDialogButtonBox.ButtonRole.AcceptRole)
        self.b_ok.setEnabled(False)
        bb.addButton(QDialogButtonBox.StandardButton.Close)
        bb.accepted.connect(self.create)
        bb.rejected.connect(self.close)
        lay.addWidget(bb)
        p, model = ai.default("chat")
        self.status.setText(f"Uses {p.name}" + (f" - {model}" if model else ""))

    def generate(self):
        if self.job is not None:
            job, self.job = self.job, None
            job.cancel()
            self.b_gen.setText("Generate")
            self.status.setText("Stopped.")
            return
        desc = self.desc.toPlainText().strip()
        if not desc:
            self.desc.setFocus()
            return
        cur = ""
        if self.replace_form:
            doc = self.win._doc(self.replace_form)
            cur = json.dumps({"props": {k: doc.form.props.get(k) for k in ("Text", "Width", "Height")},
                              "controls": [c.to_dict() for c in doc.form.controls]}, ensure_ascii=False)
        system, user = form_prompt(desc, cur)
        p, model = ai.default("chat")
        ok, why = ready(p)
        if not ok:
            theme.role(self.status, "error")
            self.status.setText(f"{p.name}: {why}")
            return
        theme.role(self.status, "muted")
        self.status.setText(f"Designing with {p.name}...")
        self.raw.clear()
        self.out.clear()
        self.form = None
        self.b_ok.setEnabled(False)
        self.b_gen.setText("Stop")
        self.job = p.chat([ai.Message("user", user)], model=model or None, system=system, temperature=0.2,
                          purpose="chat")
        self.job.delta.connect(lambda s: (self.raw.moveCursor(self.raw.textCursor().MoveOperation.End),
                                          self.raw.insertPlainText(s)))
        self.job.finished.connect(self._done)
        self.job.failed.connect(self._fail)

    def form_name(self) -> str:
        return self.replace_form or (self.name.text().strip() if self.name is not None else "Form1")

    def _done(self, text: str):
        self.job = None
        self.b_gen.setText("Generate")
        self.raw.setPlainText(text)
        try:
            data = _loads_lenient(text)
            self.form, warnings = sanitize_form(data, self.form_name())
        except Exception as e:  # noqa: BLE001
            theme.role(self.status, "error")
            self.status.setText(f"{e}  Try Generate again or describe the form differently.")
            return
        f = self.form
        if self.replace_form:
            self._show_plan(warnings)
            return
        self.out.addItem(f"Form {f.name}: \"{f.props.get('Text')}\"  {f.props['Width']} x {f.props['Height']}")
        for c in f.controls:
            pos = "" if c.ctype.nonvisual else f"  at {c.props['Left']},{c.props['Top']}  " \
                                               f"{c.props['Width']} x {c.props['Height']}"
            text_ = c.props.get("Text")
            self.out.addItem(f"   {c.name} ({c.type})" + (f" \"{text_}\"" if text_ and text_ != c.name else "")
                             + (f"  in {c.parent}" if c.parent else "") + pos)
        for w in warnings:
            self.out.addItem(f"   note: {w}")
        theme.role(self.status, "success")
        self.status.setText(f"{len(f.controls)} controls - press "
                            f"{'Apply to Form' if self.replace_form else 'Create Form'}.")
        self.b_ok.setEnabled(bool(f.controls))

    def _accepted(self) -> set:
        return {c for c, cb in self.cat_boxes.items() if cb.isChecked() and cb.isEnabled()}

    def _show_plan(self, warnings):
        from ..ai import form_merge as FM
        doc = self.win._doc(self.replace_form)
        self._plan = FM.plan(doc.form, self.form)
        n = FM.counts(self._plan)
        only_layout = FM.layout_request(self.desc.toPlainText())
        default = {"layout"} if only_layout else FM.SAFE_DEFAULT
        for cat, cb in self.cat_boxes.items():
            cb.blockSignals(True)
            cb.setText(f"{FM.CATEGORY_TITLES[cat]} ({n[cat]})")
            cb.setEnabled(n[cat] > 0)
            cb.setChecked(n[cat] > 0 and cat in default)
            cb.blockSignals(False)
        self._cats_changed()
        for w in warnings:
            self.out.addItem(f"   note: {w}")
        theme.role(self.status, "success")
        msg = ("Only positions and sizes are ticked (the request is about arranging). " if only_layout else "")
        if n["removed"] or n["retyped"]:
            msg += (f"The AI left out {n['removed']} control(s) and changed the type of {n['retyped']}: "
                    "not applied unless you tick them. ")
        self.status.setText(msg + "Tick what to keep and press Apply to Form (Ctrl+Z undoes it).")

    def _cats_changed(self, *_a):
        from ..ai import form_merge as FM
        plan = getattr(self, "_plan", None)
        if plan is None:
            return
        acc = self._accepted()
        self.out.clear()
        for cat, line in FM.describe(plan, 200):
            it = QListWidgetItem(("[x] " if cat in acc else "[ ] ") + line)
            if cat not in acc:
                it.setForeground(QColor("#888888"))
            self.out.addItem(it)
        self.b_ok.setEnabled(bool(acc))

    def _fail(self, msg: str):
        self.job = None
        self.b_gen.setText("Generate")
        if msg != "Cancelled":
            theme.role(self.status, "error")
            self.status.setText(msg.strip().splitlines()[0][:300] if msg.strip() else "Failed")

    def create(self):
        if self.form is None:
            return
        form = self.form
        if self.replace_form:
            from ..ai import form_merge as FM
            form = FM.merge(self.win._doc(self.replace_form).form, self.form, self._accepted())
        try:
            name = apply_generated_form(self.win, form, self.replace_form,
                                        self.lang.currentData() if self.lang is not None else None)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "AI", str(e))
            return
        if name:
            self.close()

    def closeEvent(self, e):
        if self.job is not None:
            job, self.job = self.job, None
            job.cancel()
        super().closeEvent(e)


def apply_generated_form(win, form, replace_form: str | None = None, language: str | None = None) -> str | None:
    """Put a generated Form into the project: replace the design of an open form (undoable) or
    create a new form (files + designer code) and open it in the designer."""
    import os
    if replace_form:
        doc = win._doc(replace_form)
        doc.checkpoint()
        keep = doc.form.props.get("Name")
        doc.form.props.update({k: v for k, v in form.props.items() if k != "Name"})
        doc.form.props["Name"] = keep
        doc.form.controls = form.controls
        doc.selection = []
        doc.structureChanged.emit()
        doc.controlChanged.emit(None)
        doc.selectionChanged.emit(None)
        doc.set_modified()
        doc.undoStateChanged.emit()
        win.open_designer(replace_form)
        return replace_form
    from ..languages import plugin_for_form
    from ..workspace import create_form
    proj = win.project
    name = form.name
    if not _IDENT.match(name) or name.lower() in (f.lower() for f in proj.forms) or \
            name.lower() in (os.path.splitext(m)[0].lower() for m in proj.modules):
        raise ValueError(f"'{name}' is not a valid new form name.")
    win.save_all()
    create_form(proj, name, language)
    form.save(proj.form_path(name))
    fp = plugin_for_form(proj, name)
    code_path = proj.folder / fp.code_file(name)
    code = code_path.read_text(encoding="utf-8") if code_path.exists() else ""
    (proj.folder / fp.designer_file(name)).write_text(fp.generate_designer(form, code), encoding="utf-8")
    try:
        win._reload_startup_code()
    except Exception:  # noqa: BLE001
        pass
    win._fill_solution()
    win.open_designer(name)
    _log(win, f"[ai] Generated form {name} ({len(form.controls)} controls)")
    return name


# ============================================================================ event handlers
class HandlerDialog(QDialog):
    def __init__(self, ctl: AIEditor, form_name: str, ctrl):
        super().__init__(ctl.win)
        self.ctl, self.win, self.form_name, self.ctrl = ctl, ctl.win, form_name, ctrl
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        who = ctrl.name if ctrl is not None else form_name
        self.setWindowTitle(f"Generate Event Handler - {who}")
        self.resize(560, 300)
        self.job = None
        fp = self.win.plugin_for_form(form_name)
        self.fp = fp
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Event:"))
        self.event = QComboBox()
        for ev in fp.events_for(ctrl):
            self.event.addItem(ev)
        de = ctrl.ctype.default_event if ctrl is not None else "Load"
        if de:
            self.event.setCurrentIndex(max(0, self.event.findText(de)))
        row.addWidget(self.event, 1)
        lay.addLayout(row)
        lay.addWidget(QLabel("What should happen? (any language)"))
        self.desc = QPlainTextEdit()
        self.desc.setPlaceholderText("Check that the name is not empty, then show a greeting in lblResult")
        lay.addWidget(self.desc, 1)
        self.status = QLabel()
        theme.role(self.status, "muted")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        bb = QDialogButtonBox()
        self.b_go = bb.addButton("Generate", QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton(QDialogButtonBox.StandardButton.Close)
        bb.accepted.connect(self.generate)
        bb.rejected.connect(self.close)
        lay.addWidget(bb)
        p, model = ai.default("edit")
        self.status.setText(f"Uses {p.name}" + (f" - {model}" if model else "") +
                            ". The code is shown as a diff before it is added.")

    def generate(self):
        if self.job is not None:
            return
        desc = self.desc.toPlainText().strip()
        if not desc:
            self.desc.setFocus()
            return
        ev = self.event.currentText()
        doc = self.win._doc(self.form_name)
        doc.eventRequested.emit(self.ctrl, ev)            # creates / finds the handler and opens the code
        cv = self.win.codeviews.get(self.form_name)
        if cv is None:
            self.status.setText("Cannot open the code of the form.")
            return
        ed = cv.editor
        handler = self.fp.handler_for(doc.form, self.ctrl, ev)
        code = ed.toPlainText()
        hline = self.fp.find_handler(code, handler)
        lines = code.split("\n")
        l1, c1, l2, c2 = get_selection(ed)
        target = l1 if (l1, c1) != (l2, c2) else get_cursor(ed)[0]
        if hline < 0 or target >= len(lines):
            target = min(len(lines) - 1, max(0, hline + 1))
        cur = lines[target]
        unit = "\t" if "\n\t" in code else "    "
        ind = indent_of(cur) if cur.strip() in ("pass", "") and indent_of(cur) else \
            indent_of(lines[hline] if 0 <= hline < len(lines) else "") + unit
        replace_line = cur.strip() in ("pass", "")
        self.target = (target, replace_line, ind, code)
        names = ", ".join(f"{c.name} ({c.type})" for c in doc.form.controls)
        lang = self.fp.display_name or self.fp.id
        ctx = "\n".join(lines[max(0, hline - 3):hline + 12]) if hline >= 0 else ""
        system = ("You write the body of an event handler for a Visual-Basic-like RAD IDE. Reply with ONLY the "
                  "statements of the body (no function header, no 'end' line) in one fenced code block.")
        user = (f"Language/toolkit: {lang}\nForm {self.form_name} has these controls: {names or '(none)'}\n"
                f"Handler: {handler} (event {ev} of {self.ctrl.name if self.ctrl else self.form_name})\n\n"
                f"The handler in the file now:\n{_fence('', ctx)}\n\nThe whole code file for reference:\n"
                f"{_fence('', code[:9000])}\n\nWhat the handler should do: {desc}")
        p, model = ai.default("edit")
        ok, why = ready(p)
        if not ok:
            theme.role(self.status, "error")
            self.status.setText(f"{p.name}: {why}")
            return
        self.ed = ed
        theme.role(self.status, "muted")
        self.status.setText(f"Writing {handler} with {p.name}...")
        self.b_go.setEnabled(False)
        self.job = p.chat([ai.Message("user", user)], model=model or None, system=system, temperature=0.2,
                          purpose="edit")
        self.job.finished.connect(self._done)
        self.job.failed.connect(self._fail)

    def new_code(self, answer: str) -> str:
        target, replace_line, ind, code = self.target
        body = reindent(strip_fences(answer).strip("\n"), ind)
        lines = code.split("\n")
        if replace_line:
            lines[target:target + 1] = body.split("\n")
        else:
            lines[target + 1:target + 1] = body.split("\n")
        return "\n".join(lines)

    def _done(self, text: str):
        self.job = None
        self.b_go.setEnabled(True)
        old = self.target[3]
        new = self.new_code(text)
        if self.ed.toPlainText() != old:
            self.status.setText("The code changed meanwhile - generate again.")
            return
        try:
            from ..ai.diffview import DiffReview
            res = DiffReview(self, editor_path(self.ed), old, new, title="Review the generated event handler").exec()
        except Exception:  # noqa: BLE001
            res = new
        if res is None:
            self.status.setText("Rejected.")
            return
        set_whole_text(self.ed, res)
        self.ed.goto_line(self.target[0])
        _status(self.win, "Event handler added (Ctrl+Z to undo)", 4000)
        self.close()

    def _fail(self, msg: str):
        self.job = None
        self.b_go.setEnabled(True)
        if msg != "Cancelled":
            theme.role(self.status, "error")
            self.status.setText(msg.strip().splitlines()[0][:300] if msg.strip() else "Failed")

    def closeEvent(self, e):
        if self.job is not None:
            job, self.job = self.job, None
            job.cancel()
        super().closeEvent(e)
