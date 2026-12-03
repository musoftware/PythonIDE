"""Code snippets and their manager (editor_extras.py)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
    QSplitter, QVBoxLayout, QWidget)
from PyQt6.QtGui import QFont
from dataclasses import dataclass
from ._editor_common import _theme_mod, current_editor, is_monaco, rx, user_dir


# ============================================================================ snippets
@dataclass
class Snippet:
    name: str
    prefix: str
    body: str
    description: str = ""
    scope: str = ""            # global snippets: "python,javascript" (empty = every language)
    source: str = "user"       # user | global | project


def _strip_jsonc(text: str) -> str:
    """VS Code snippet files are JSON with comments and trailing commas."""
    out, i, n = [], 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def parse_snippets(text: str, source: str = "user") -> list[Snippet]:
    data = json.loads(_strip_jsonc(text) or "{}")
    out = []
    if not isinstance(data, dict):
        return out
    for name, s in data.items():
        if not isinstance(s, dict) or "body" not in s:
            continue
        body = s.get("body")
        body = "\n".join(str(x) for x in body) if isinstance(body, list) else str(body)
        prefixes = s.get("prefix") or name
        prefixes = [str(p) for p in prefixes] if isinstance(prefixes, list) else [str(prefixes)]
        desc = s.get("description") or ""
        desc = "\n".join(desc) if isinstance(desc, list) else str(desc)
        scope = str(s.get("scope") or "")
        for p in prefixes:
            out.append(Snippet(name, p, body, desc, scope, source))
    return out


def snippets_to_json(snips: list[Snippet], with_scope: bool = False) -> str:
    data: dict = {}
    for s in snips:
        key = s.name
        if key in data:                 # the same name with several prefixes
            pre = data[key]["prefix"]
            data[key]["prefix"] = (pre if isinstance(pre, list) else [pre]) + [s.prefix]
            continue
        item = {"prefix": s.prefix, "body": s.body.split("\n"), "description": s.description}
        if with_scope and s.scope:
            item["scope"] = s.scope
        data[key] = item
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def snippets_dir() -> Path:
    d = user_dir() / "snippets"
    d.mkdir(parents=True, exist_ok=True)
    return d


GLOBAL = "global"


def snippet_file(lang: str) -> Path:
    return snippets_dir() / ("global.code-snippets" if lang == GLOBAL else f"{lang}.json")


def load_snippets(lang: str) -> list[Snippet]:
    p = snippet_file(lang)
    if not p.is_file():
        return []
    try:
        return parse_snippets(p.read_text(encoding="utf-8"), GLOBAL if lang == GLOBAL else "user")
    except (OSError, ValueError):
        return []


def save_snippets(lang: str, snips: list[Snippet]) -> Path:
    p = snippet_file(lang)
    p.write_text(snippets_to_json(snips, with_scope=(lang == GLOBAL)), encoding="utf-8")
    return p


def user_languages() -> list[str]:
    return sorted(p.stem for p in snippets_dir().glob("*.json"))


def project_snippets(folder) -> list[Snippet]:
    out = []
    if not folder:
        return out
    for f in sorted((Path(folder) / ".vscode").glob("*.code-snippets")):
        try:
            out += parse_snippets(f.read_text(encoding="utf-8"), "project")
        except (OSError, ValueError):
            continue
    return out


def snippet_map(project_folder=None) -> dict:
    """languageId ('*' = every language) -> [{name, prefix, body, description}] for editor_extras.js."""
    res: dict = {}

    def add(lang, s):
        res.setdefault(lang, []).append({"name": s.name, "prefix": s.prefix, "body": s.body,
                                         "description": s.description})
    for lang in user_languages():
        for s in load_snippets(lang):
            add(lang, s)
    for s in load_snippets(GLOBAL) + project_snippets(project_folder):
        scopes = [x.strip() for x in s.scope.split(",") if x.strip()] or ["*"]
        for sc in scopes:
            add(sc, s)
    return res


def snippets_for(lang: str, project_folder=None) -> list[dict]:
    m = snippet_map(project_folder)
    return m.get(lang, []) + m.get("*", [])


def known_languages() -> list[str]:
    try:
        from ..monaco_editor import MONACO_LANG
        langs = set(MONACO_LANG.values())
    except Exception:  # noqa: BLE001
        langs = {"python", "javascript", "typescript", "csharp", "java", "html", "css", "php"}
    try:
        from ..languages import all_plugins
        from ..monaco_editor import MONACO_LANG as ML
        for p in all_plugins():
            if ML.get(getattr(p, "code_ext", ""), "custom") == "custom":
                langs.add(f"rad-{p.id}")
    except Exception:  # noqa: BLE001
        pass
    langs.update(user_languages())
    langs.discard("custom")
    return sorted(langs)


class SnippetsDialog(QDialog):
    """Tools > Code Snippets Manager: user snippets per language (VS Code JSON format)."""

    def __init__(self, ext, lang: str | None = None):
        super().__init__(ext.win)
        self.ext = ext
        self.setWindowTitle("Code Snippets Manager")
        self.resize(860, 560)
        self.snips: list[Snippet] = []
        self.dirty = False
        self._loading = False
        top = QHBoxLayout()
        top.addWidget(QLabel("Language:"))
        self.lang = QComboBox()
        self.lang.addItem("Global (all languages, with scope)", GLOBAL)
        for lid in known_languages():
            self.lang.addItem(lid, lid)
        top.addWidget(self.lang, 1)
        b_imp = QPushButton("Import...")
        b_exp = QPushButton("Export...")
        b_imp.clicked.connect(self.import_file)
        b_exp.clicked.connect(self.export_file)
        top.addWidget(b_imp)
        top.addWidget(b_exp)

        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._show)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self.list, 1)
        row = QHBoxLayout()
        b_new, b_del = QPushButton("New"), QPushButton("Delete")
        b_new.clicked.connect(self.new)
        b_del.clicked.connect(self.delete)
        row.addWidget(b_new)
        row.addWidget(b_del)
        lv.addLayout(row)

        right = QWidget()
        f = QFormLayout(right)
        self.e_name, self.e_prefix, self.e_desc, self.e_scope = QLineEdit(), QLineEdit(), QLineEdit(), QLineEdit()
        self.e_prefix.setPlaceholderText("what you type, e.g. forr  (several: forr, fori)")
        self.e_scope.setPlaceholderText("python,javascript  (empty = every language)")
        self.e_body = QPlainTextEdit()
        mono = QFont("Consolas", 10)
        self.e_body.setFont(mono)
        self.e_body.setPlaceholderText("for ${1:i} in range(${2:10}):\n    $0")
        f.addRow("Name:", self.e_name)
        f.addRow("Prefix:", self.e_prefix)
        f.addRow("Description:", self.e_desc)
        f.addRow("Scope:", self.e_scope)
        f.addRow("Body:", self.e_body)
        hint = QLabel("Tab stops: $1, $2 ... $0 (final caret). Placeholders: ${1:name}. Choices: ${1|one,two|}. "
                      "Variables: $TM_FILENAME, $TM_SELECTED_TEXT, $CLIPBOARD, $CURRENT_YEAR ... "
                      "Files: VS Code snippet JSON, stored in " + str(snippets_dir()))
        hint.setWordWrap(True)
        _theme_mod().role(hint, "muted")
        f.addRow(hint)
        for w in (self.e_name, self.e_prefix, self.e_desc, self.e_scope):
            w.textEdited.connect(self._edited)
        self.e_body.textChanged.connect(self._edited)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([280, 580])
        box = QDialogButtonBox()
        self.b_insert = box.addButton("Insert into Editor", QDialogButtonBox.ButtonRole.ActionRole)
        self.b_save = box.addButton("Save", QDialogButtonBox.ButtonRole.ApplyRole)
        box.addButton(QDialogButtonBox.StandardButton.Close)
        self.b_insert.clicked.connect(self.insert)
        self.b_save.clicked.connect(self.save)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(split, 1)
        lay.addWidget(box)
        self.lang.currentIndexChanged.connect(self._load)
        if lang:
            i = self.lang.findData(lang)
            if i < 0:
                self.lang.addItem(lang, lang)
                i = self.lang.count() - 1
            self.lang.setCurrentIndex(i)
        self._load()

    # ---------------------------------------------------------------- data
    def current_lang(self) -> str:
        return self.lang.currentData() or GLOBAL

    def _load(self, *_):
        if self.dirty:
            self._commit()
        self.snips_lang = self.current_lang()
        self.snips = self._group(load_snippets(self.snips_lang))
        self.e_scope.setEnabled(self.current_lang() == GLOBAL)
        self._fill()

    def _fill(self, select: int = 0):
        self._loading = True
        self.list.clear()
        for s in self.snips:
            QListWidgetItem(f"{s.prefix}  -  {s.name}", self.list)
        self._loading = False
        if self.snips:
            self.list.setCurrentRow(max(0, min(select, len(self.snips) - 1)))
        else:
            self._show(-1)

    def _show(self, row: int):
        if self._loading:
            return
        self._loading = True
        s = self.snips[row] if 0 <= row < len(self.snips) else None
        for w, v in ((self.e_name, s.name if s else ""), (self.e_prefix, s.prefix if s else ""),
                     (self.e_desc, s.description if s else ""), (self.e_scope, s.scope if s else "")):
            w.setText(v)
        self.e_body.setPlainText(s.body if s else "")
        for w in (self.e_name, self.e_prefix, self.e_desc, self.e_body):
            w.setEnabled(s is not None)
        self._loading = False

    def _edited(self, *_):
        if self._loading:
            return
        row = self.list.currentRow()
        if not 0 <= row < len(self.snips):
            return
        s = self.snips[row]
        s.name = self.e_name.text().strip() or s.prefix
        s.prefix = self.e_prefix.text().strip()
        s.description = self.e_desc.text()
        s.scope = self.e_scope.text().strip()
        s.body = self.e_body.toPlainText()
        it = self.list.item(row)
        if it is not None:
            it.setText(f"{s.prefix}  -  {s.name}")
        self.dirty = True

    @staticmethod
    def _group(snips: list[Snippet]) -> list[Snippet]:
        """One row per snippet name; several prefixes are shown as 'log, clg'."""
        out: dict = {}
        for s in snips:
            if s.name in out:
                out[s.name].prefix += ", " + s.prefix
            else:
                out[s.name] = Snippet(s.name, s.prefix, s.body, s.description, s.scope, s.source)
        return list(out.values())

    @staticmethod
    def _ungroup(snips: list[Snippet]) -> list[Snippet]:
        out = []
        for s in snips:
            for p in [x.strip() for x in s.prefix.split(",") if x.strip()]:
                out.append(Snippet(s.name, p, s.body, s.description, s.scope, s.source))
        return out

    def _commit(self):
        save_snippets(self.snips_lang, self._ungroup([s for s in self.snips if s.prefix and s.body]))
        self.dirty = False
        self.ext.push_snippets()

    def save(self):
        self._commit()
        self.ext.win.statusBar().showMessage(f"Snippets saved: {snippet_file(self.snips_lang)}", 4000)

    def new(self):
        n = 1
        while any(s.prefix == f"snippet{n}" for s in self.snips):
            n += 1
        self.snips.append(Snippet(f"New snippet {n}", f"snippet{n}", "${1:text}$0", ""))
        self.dirty = True
        self._fill(len(self.snips) - 1)
        self.e_prefix.setFocus()

    def delete(self):
        row = self.list.currentRow()
        if 0 <= row < len(self.snips):
            del self.snips[row]
            self.dirty = True
            self._fill(row)

    def import_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Import Snippets", "", "VS Code snippets (*.json *.code-snippets);;All files (*)")
        if f:
            self.import_path(Path(f))

    def import_path(self, path: Path) -> int:
        try:
            new = parse_snippets(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Import Snippets", f"Cannot read {path.name}:\n{e}")
            return 0
        if any(s.scope for s in new) and self.current_lang() != GLOBAL:
            self.lang.setCurrentIndex(self.lang.findData(GLOBAL))
        have = {(s.name, s.prefix) for s in self._ungroup(self.snips)}
        added = [s for s in new if (s.name, s.prefix) not in have]
        self.snips = self._group(self._ungroup(self.snips) + added)
        self.dirty = True
        self.save()
        self._fill(len(self.snips) - 1)
        return len(added)

    def export_file(self):
        f, _ = QFileDialog.getSaveFileName(self, "Export Snippets", f"{self.current_lang()}.code-snippets",
                                           "VS Code snippets (*.code-snippets *.json)")
        if f:
            self.export_path(Path(f))

    def export_path(self, path: Path):
        path.write_text(snippets_to_json(self._ungroup(self.snips), with_scope=True), encoding="utf-8")

    def insert(self):
        row = self.list.currentRow()
        ed = current_editor(self.ext.win)
        if 0 <= row < len(self.snips) and is_monaco(ed):
            rx(ed, f"radex.insertSnippet({json.dumps(self.snips[row].body)});")

    def done(self, r):
        if self.dirty:
            self.save()
        super().done(r)
