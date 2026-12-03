"""Type tables and C# text helpers of the WinForms support (winforms_cs.py)."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..importers.exe.dotnet import COLOR_NAMES


# ============================================================================ type tables
WF_TO_NEUTRAL = {
    "Button": "Button", "Label": "Label", "TextBox": "TextBox", "RichTextBox": "TextBox",
    "MaskedTextBox": "TextBox", "CheckBox": "CheckBox", "RadioButton": "RadioButton", "ListBox": "ListBox",
    "CheckedListBox": "ListBox", "ComboBox": "ComboBox", "PictureBox": "PictureBox",
    "ProgressBar": "ProgressBar", "NumericUpDown": "NumericUpDown", "TrackBar": "TrackBar",
    "Panel": "Panel", "FlowLayoutPanel": "Panel", "TableLayoutPanel": "Panel", "SplitContainer": "Panel",
    "GroupBox": "GroupBox", "Timer": "Timer", "MenuStrip": "MenuStrip", "ToolStrip": "ToolStrip",
    "StatusStrip": "StatusBar", "TabControl": "TabControl", "TreeView": "TreeView", "ListView": "ListView",
    "DataGridView": "DataGridView", "DateTimePicker": "DateTimePicker", "LinkLabel": "LinkLabel",
    "OpenFileDialog": "OpenFileDialog", "SaveFileDialog": "SaveFileDialog", "ColorDialog": "ColorDialog",
    "FontDialog": "FontDialog", "FolderBrowserDialog": "FolderBrowserDialog",
}


NEUTRAL_TO_WF = {
    "Button": "Button", "Label": "Label", "TextBox": "TextBox", "CheckBox": "CheckBox",
    "RadioButton": "RadioButton", "ListBox": "ListBox", "ComboBox": "ComboBox", "PictureBox": "PictureBox",
    "ProgressBar": "ProgressBar", "NumericUpDown": "NumericUpDown", "TrackBar": "TrackBar", "Panel": "Panel",
    "GroupBox": "GroupBox", "Timer": "Timer", "MenuStrip": "MenuStrip", "ToolStrip": "ToolStrip",
    "StatusBar": "StatusStrip", "TabControl": "TabControl", "TreeView": "TreeView", "ListView": "ListView",
    "DataGridView": "DataGridView", "DateTimePicker": "DateTimePicker", "LinkLabel": "LinkLabel",
    "OpenFileDialog": "OpenFileDialog", "SaveFileDialog": "SaveFileDialog", "ColorDialog": "ColorDialog",
    "FontDialog": "FontDialog", "FolderBrowserDialog": "FolderBrowserDialog",
}


# components created with (this.components) and kept in the tray (no Controls.Add)
COMPONENT_TYPES = {"Timer", "ToolTip", "ImageList", "ErrorProvider", "ContextMenuStrip", "BindingSource",
                   "NotifyIcon", "HelpProvider"}


NONVISUAL_WF = COMPONENT_TYPES | {"OpenFileDialog", "SaveFileDialog", "ColorDialog", "FontDialog",
                                  "FolderBrowserDialog", "BackgroundWorker", "PrintDocument", "PrintDialog",
                                  "PageSetupDialog", "PrintPreviewDialog", "FileSystemWatcher", "SerialPort",
                                  "DataSet", "EventLog", "Process"}


MENU_ITEM_TYPES = {"ToolStripMenuItem", "ToolStripButton", "ToolStripSeparator", "ToolStripLabel",
                   "ToolStripDropDownButton", "ToolStripSplitButton", "ToolStripStatusLabel",
                   "ToolStripComboBox", "ToolStripTextBox", "ToolStripProgressBar"}


MENU_OWNER_TYPES = {"MenuStrip", "ToolStrip", "StatusStrip", "ContextMenuStrip"}


UVSBC = {"Button", "CheckBox", "RadioButton", "TabPage"}   # UseVisualStyleBackColor = true in VS


# neutral event -> .NET event, (delegate, EventArgs) of the .NET event
EVENT_TO_NET = {"CellChanged": "CellValueChanged"}


EVENT_SIG = {
    "MouseDown": ("MouseEventHandler", "MouseEventArgs"), "MouseUp": ("MouseEventHandler", "MouseEventArgs"),
    "MouseMove": ("MouseEventHandler", "MouseEventArgs"), "MouseWheel": ("MouseEventHandler", "MouseEventArgs"),
    "MouseClick": ("MouseEventHandler", "MouseEventArgs"),
    "MouseDoubleClick": ("MouseEventHandler", "MouseEventArgs"),
    "KeyDown": ("KeyEventHandler", "KeyEventArgs"), "KeyUp": ("KeyEventHandler", "KeyEventArgs"),
    "KeyPress": ("KeyPressEventHandler", "KeyPressEventArgs"),
    "FormClosing": ("FormClosingEventHandler", "FormClosingEventArgs"),
    "FormClosed": ("FormClosedEventHandler", "FormClosedEventArgs"),
    "CellValueChanged": ("DataGridViewCellEventHandler", "DataGridViewCellEventArgs"),
    "CellClick": ("DataGridViewCellEventHandler", "DataGridViewCellEventArgs"),
    "LinkClicked": ("LinkLabelLinkClickedEventHandler", "LinkLabelLinkClickedEventArgs"),
    "AfterSelect": ("TreeViewEventHandler", "TreeViewEventArgs"),
}


FORMS_NS = "System.Windows.Forms"


DRAWING_NS = "System.Drawing"


HIDDEN = ("_wf", "_wft", "_wfp")  # hidden control props: original name / original .NET type / split panel of


LAYOUT_PANELS = {"TableLayoutPanel", "FlowLayoutPanel"}   # .NET places their children (cells / flow)


# neutral property -> how the Properties window names it for a WinForms form (.NET names)
NET_PROPERTY_LABELS = {
    "Left": "Location.X", "Top": "Location.Y", "Width": "Size.Width", "Height": "Size.Height",
    "FontName": "Font.Name", "FontSize": "Font.Size", "FontBold": "Font.Bold", "FontItalic": "Font.Italic",
    "ToolTip": "ToolTip on toolTip1", "Parent": "Parent (Controls.Add)", "TabPage": "Parent TabPage index",
}


def short(t: str) -> str:
    return t.split(".")[-1].split("<")[0]


def _color_hex(v) -> str:
    """Neutral colour of a literal value: #RRGGBB, '' for SystemColors / unknown names."""
    if isinstance(v, tuple) and v[0] == "color":
        return v[1]
    if isinstance(v, tuple) and v[0] == "enum":
        q = v[1]
        if "SystemColors" in q:
            return ""
        return COLOR_NAMES.get(q.split(".")[-1].lower(), "")
    return ""


_HEX_TO_NAME = {}


_PROPER = {n.lower(): n for n in (
    "Black White Red Green Blue Yellow Gray DarkGray LightGray Silver Maroon Navy Purple Teal Olive Lime Aqua "
    "Cyan Fuchsia Magenta Orange DarkOrange Pink Brown Gold DarkBlue DarkRed DarkGreen LightBlue LightGreen "
    "LightYellow LightPink SteelBlue RoyalBlue DodgerBlue SkyBlue Crimson Indigo Violet Khaki Beige Ivory "
    "Lavender Salmon Tomato Coral Chocolate Tan Wheat SeaGreen").split()}


def _enum_last(v) -> str:
    if isinstance(v, tuple) and v[0] == "enum":
        return v[1].split("|")[-1].split(".")[-1]
    return ""


# ============================================================================ text scanning
def skip_string_cs(src: str, i: int) -> int:
    """Index after the C# string / char literal starting at src[i] (a quote, maybe after @ or $)."""
    n = len(src)
    j = i
    verbatim = False
    while j < n and src[j] in "@$":
        verbatim = verbatim or src[j] == "@"
        j += 1
    q = src[j]
    if q == '"' and src.startswith('"""', j):            # raw string literal
        k = src.find('"""', j + 3)
        return n if k < 0 else k + 3
    j += 1
    while j < n:
        c = src[j]
        if c == "\\" and not verbatim:
            j += 2
            continue
        if c == q:
            if verbatim and q == '"' and src.startswith('""', j):
                j += 2
                continue
            return j + 1
        if c == "\n" and not verbatim:
            return j
        j += 1
    return n


def mask_cs(src: str) -> str:
    """Same length as src with strings / chars / comments replaced by spaces (newlines kept)."""
    out = list(src)
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "/" and src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        if c == "/" and src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
            continue
        if c in "\"'" or (c in "@$" and i + 1 < n and src[i + 1] in "\"@$"):
            j = skip_string_cs(src, i)
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = max(j, i + 1)
            continue
        i += 1
    return "".join(out)


@dataclass
class Stmt:
    start: int                 # full span (line-based) in the file text
    end: int
    s0: int                    # exact statement span
    s1: int
    text: str
    kind: str = "other"        # comment | directive | new | prop | event | add | items | call | decl | other
    owner: str | None = None   # control / item name, "" = the form, None = unknown
    prop: str = ""             # .NET property path for kind == "prop"
    node: object = None        # value AST (C# parser of radide.importers.exe.dotnet)
    args: list = field(default_factory=list)
    wtype: str = ""
    method: str = ""
    indent: str = ""
    refs: set = field(default_factory=set)      # identifiers referenced (outside strings)
