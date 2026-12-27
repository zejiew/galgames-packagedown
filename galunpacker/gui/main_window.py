"""Native PySide6 Desktop GUI for GalUnpacker."""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, List, Optional, Tuple

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QPoint,
    QSettings,
    QSortFilterProxyModel,
    Qt,
    QThread,
    Signal,
)
from PySide6.QtGui import QAction, QCloseEvent, QDragEnterEvent, QDropEvent, QIcon, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableView,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from galunpacker.bridges.external_tools import ExternalToolBridge
from galunpacker.core.extractor import extract_target, scan_target
from galunpacker.core.logging_utils import LOGGER_NAME, get_logger
from galunpacker.core.models import AssetCategory, ExtractOptions, ExtractResult, ProgressEvent, ScanResult
from galunpacker.core.registry import registry
from galunpacker.engines import register_builtin_engines

logger = get_logger("gui")

_MAX_SCRIPT_PREVIEW_CHARS = 300_000

DARK_QSS = """
QMainWindow, QWidget {
    background-color: #10141f;
    color: #eef2ff;
    font-family: "Segoe UI", "Microsoft YaHei";
    font-size: 13px;
}
QGroupBox {
    border: 1px solid #27314a;
    border-radius: 10px;
    margin-top: 12px;
    padding: 12px;
    font-weight: bold;
    color: #c4d0ff;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}
QLineEdit, QTextEdit, QTableView, QComboBox, QSpinBox {
    background-color: #161c2d;
    border: 1px solid #2a3552;
    border-radius: 6px;
    padding: 6px;
    color: #eef2ff;
}
QTableView {
    gridline-color: #202940;
    selection-background-color: #3a2f72;
    selection-color: #ffffff;
}
QPushButton {
    background-color: #212a42;
    border: 1px solid #35446b;
    border-radius: 7px;
    padding: 7px 14px;
    color: #eef2ff;
    font-weight: 600;
}
QPushButton:hover { border-color: #7c5cff; background-color: #2a3556; }
QPushButton#primaryBtn {
    background-color: #7c5cff;
    border: none;
    padding: 10px 18px;
    font-size: 14px;
}
QPushButton#primaryBtn:hover { background-color: #8f73ff; }
QPushButton#dangerBtn {
    background-color: #3a1d2a;
    border: 1px solid #ef4444;
    color: #fca5a5;
    padding: 10px 14px;
}
QPushButton#dangerBtn:hover { background-color: #5c2233; color: #ffffff; }
QPushButton#dangerBtn:disabled { opacity: 0.45; border-color: #4b2d37; color: #7a5c66; }
QProgressBar {
    border: 1px solid #2a3552;
    border-radius: 6px;
    background-color: #161c2d;
    text-align: center;
    height: 22px;
}
QProgressBar::chunk {
    background-color: #7c5cff;
    border-radius: 5px;
}
QTabWidget::pane { border: 1px solid #27314a; border-radius: 8px; }
QTabBar::tab {
    background: #161c2d;
    padding: 8px 14px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 3px;
}
QTabBar::tab:selected { background: #7c5cff; color: white; }
QHeaderView::section {
    background-color: #1b2236;
    color: #aab6d6;
    padding: 6px;
    border: none;
    border-bottom: 1px solid #2a3552;
}
"""


# Row format: (name, category_value, category_label, info_text, path_or_archive)
AssetRow = Tuple[str, str, str, str, str]


class AssetTableModel(QAbstractTableModel):
    """Virtualized table model supporting tens of thousands of Galgame assets smoothly."""

    HEADERS = ("资源名", "分类", "尺寸/信息", "输出路径 / 来源")
    CATEGORY_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._rows: List[AssetRow] = []

    def set_rows(self, rows: List[AssetRow]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else 4

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return row[0]
            if col == 1:
                return row[2]
            if col == 2:
                return row[3]
            if col == 3:
                return row[4]
        elif role == self.CATEGORY_ROLE:
            return row[1]
        elif role == Qt.ItemDataRole.ToolTipRole:
            return row[4] if col == 3 else row[0]
        return None

    def get_row(self, row_idx: int) -> Optional[AssetRow]:
        if 0 <= row_idx < len(self._rows):
            return self._rows[row_idx]
        return None


class AssetFilterProxyModel(QSortFilterProxyModel):
    """Fast proxy model filtering assets by category and keyword."""

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._category_filter: str = "all"
        self._query: str = ""

    def _refresh_filter(self) -> None:
        if hasattr(self, "beginFilterChange") and hasattr(self, "endFilterChange"):
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self.invalidateFilter()

    def set_category_filter(self, category: str) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
        self._category_filter = category or "all"
        self._refresh_filter()

    def set_search_query(self, query: str) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
        self._query = query.strip().lower()
        self._refresh_filter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, AssetTableModel):
            return True
        row = model.get_row(source_row)
        if row is None:
            return False
        if self._category_filter != "all" and row[1] != self._category_filter:
            return False
        if self._query:
            if self._query not in row[0].lower() and self._query not in row[4].lower():
                return False
        return True


class _QtLogSignalBridge(QObject):
    log_emitted = Signal(str)


class _QtLogHandler(logging.Handler):
    """Thread-safe logging handler bridging Python logging records into Qt main thread."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.bridge = _QtLogSignalBridge()
        self.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.bridge.log_emitted.emit(msg)
        except Exception:
            pass


class ScanWorker(QThread):
    finished_sig = Signal(object)
    error_sig = Signal(str)

    def __init__(self, target_path: str, allow_carver: bool, cancel_event: threading.Event) -> None:
        super().__init__()
        self.target_path = target_path
        self.allow_carver = allow_carver
        self.cancel_event = cancel_event

    def run(self) -> None:
        try:
            res = scan_target(
                self.target_path,
                allow_carver=self.allow_carver,
                cancel_event=self.cancel_event,
            )
            self.finished_sig.emit(res)
        except Exception as exc:
            self.error_sig.emit(str(exc))


class ExtractWorker(QThread):
    progress_sig = Signal(int, int, str)
    finished_sig = Signal(object)
    error_sig = Signal(str)

    def __init__(self, target_path: str, options: ExtractOptions, cancel_event: threading.Event) -> None:
        super().__init__()
        self.target_path = target_path
        self.options = options
        self.cancel_event = cancel_event

    def run(self) -> None:
        try:
            def on_prog(ev: ProgressEvent) -> None:
                self.progress_sig.emit(ev.current, ev.total, ev.message)

            res = extract_target(
                self.target_path,
                self.options,
                progress_cb=on_prog,
                cancel_event=self.cancel_event,
            )
            self.finished_sig.emit(res)
        except Exception as exc:
            self.error_sig.emit(str(exc))


def _find_free_port(preferred: int = 8765) -> int:
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
        except OSError:
            continue
    return preferred


def _resolve_icon_path() -> Optional[Path]:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = Path(sys._MEIPASS)
        candidates.append(meipass / "assets" / "app_icon.ico")
        candidates.append(meipass / "galunpacker" / "web" / "static" / "icon.png")
    root = Path(__file__).resolve().parents[2]
    candidates.append(root / "assets" / "app_icon.ico")
    candidates.append(root / "galunpacker" / "web" / "static" / "icon.png")
    for p in candidates:
        if p.is_file():
            return p
    return None


def _open_path_in_os(path: Path, reveal: bool = False) -> None:
    if sys.platform == "win32":
        if reveal and path.is_file():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            os.startfile(str(path))
    elif sys.platform == "darwin":
        cmd = ["open", "-R", str(path)] if reveal and path.is_file() else ["open", str(path)]
        subprocess.Popen(cmd)
    else:
        target = path.parent if (reveal and path.is_file()) else path
        subprocess.Popen(["xdg-open", str(target)])


class GalUnpackerMainWindow(QMainWindow):
    def __init__(self, settings: Optional[QSettings] = None) -> None:
        super().__init__()
        self.setWindowTitle("GalUnpacker — 万用 Galgame 解包器 | 构建 by 星汐&zejiew")
        self.resize(1320, 840)
        self.setAcceptDrops(True)
        icon_path = _resolve_icon_path()
        if icon_path:
            self.setWindowIcon(QIcon(str(icon_path)))

        self._settings = settings or QSettings("GalUnpacker", "GalUnpackerStudio")
        self._worker: Optional[ExtractWorker] = None
        self._scan_worker: Optional[ScanWorker] = None
        self._cancel_event: Optional[threading.Event] = None
        self._last_result: Optional[ExtractResult] = None
        self._full_dialogue_text: str = ""
        self._dialogue_txt_path: Optional[Path] = None
        self._current_preview_pixmap: Optional[QPixmap] = None
        self._web_started: bool = False
        self._web_port: int = 8765

        register_builtin_engines()
        self._build_ui()
        self._load_settings()
        self._attach_log_handler()
        self._populate_engines_tab()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)

        # Left control column
        left_panel = QWidget()
        left_panel.setFixedWidth(415)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)

        header_row = QHBoxLayout()
        header_row.setSpacing(10)
        icon_path = _resolve_icon_path()
        if icon_path:
            avatar_lbl = QLabel()
            pix = QPixmap(str(icon_path)).scaled(
                44, 44, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
            )
            avatar_lbl.setPixmap(pix)
            avatar_lbl.setFixedSize(44, 44)
            avatar_lbl.setStyleSheet("border-radius: 10px; border: 1px solid #7c5cff;")
            header_row.addWidget(avatar_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("GalUnpacker 万用解包器")
        title_lbl.setStyleSheet("font-size: 17px; font-weight: bold; color: #ffffff;")
        sub_lbl = QLabel("构建 by 星汐&zejiew · 拖入游戏目录或封包即可解包")
        sub_lbl.setStyleSheet("color: #f9a8d4; font-size: 12px; font-weight: 600;")
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        header_row.addLayout(title_col, 1)
        left_layout.addLayout(header_row)

        # Target & output paths
        path_box = QGroupBox("1. 路径配置")
        path_grid = QGridLayout(path_box)
        self.target_edit = QLineEdit()
        self.target_edit.setPlaceholderText("拖拽或选择游戏目录 / 封包文件...")
        btn_file = QPushButton("选封包")
        btn_dir = QPushButton("选目录")
        btn_file.clicked.connect(self._browse_file)
        btn_dir.clicked.connect(self._browse_dir)

        self.output_edit = QLineEdit(str((Path.cwd() / "extracted_output").resolve()))
        btn_out = QPushButton("输出目录")
        btn_out.clicked.connect(self._browse_output)

        path_grid.addWidget(QLabel("目标:"), 0, 0)
        path_grid.addWidget(self.target_edit, 0, 1)
        path_grid.addWidget(btn_file, 0, 2)
        path_grid.addWidget(btn_dir, 0, 3)
        path_grid.addWidget(QLabel("输出:"), 1, 0)
        path_grid.addWidget(self.output_edit, 1, 1, 1, 2)
        path_grid.addWidget(btn_out, 1, 3)
        left_layout.addWidget(path_box)

        # Categories
        cat_box = QGroupBox("2. 提取资源分类")
        cat_grid = QGridLayout(cat_box)
        self.cat_checks: dict[AssetCategory, QCheckBox] = {}
        default_on = {
            AssetCategory.CG,
            AssetCategory.SPRITE,
            AssetCategory.BG,
            AssetCategory.VIDEO,
            AssetCategory.AUDIO,
            AssetCategory.SCRIPT,
        }
        for idx, cat in enumerate(AssetCategory):
            chk = QCheckBox(cat.label_zh)
            chk.setChecked(cat in default_on)
            self.cat_checks[cat] = chk
            cat_grid.addWidget(chk, idx // 2, idx % 2)
        left_layout.addWidget(cat_box)

        # Options
        opt_box = QGroupBox("3. 解码与桥接选项")
        opt_lay = QVBoxLayout(opt_box)
        self.chk_convert_img = QCheckBox("自动将 TLG5·6 / BMP / TGA / WebP 转为 PNG")
        self.chk_convert_img.setChecked(True)
        self.chk_parse_script = QCheckBox("自动解析剧情文本并导出 TXT + JSON")
        self.chk_parse_script.setChecked(True)
        self.chk_organize = QCheckBox("按资源分类自动分文件夹保存")
        self.chk_organize.setChecked(True)
        self.chk_transcode = QCheckBox("使用 FFmpeg 将老旧视频转码为 MP4")
        self.chk_bridge = QCheckBox("启用 GARbro 外部引擎兜底桥接")
        self.chk_bridge.setChecked(True)
        self.chk_carver = QCheckBox("启用通用二进制特征兜底扫描")
        self.chk_carver.setChecked(True)
        for w in (
            self.chk_convert_img,
            self.chk_parse_script,
            self.chk_organize,
            self.chk_transcode,
            self.chk_bridge,
            self.chk_carver,
        ):
            opt_lay.addWidget(w)
        left_layout.addWidget(opt_box)

        # Action buttons
        btn_row = QHBoxLayout()
        self.scan_btn = QPushButton("🔍 扫描识别")
        self.scan_btn.clicked.connect(self._on_scan)
        self.extract_btn = QPushButton("🚀 开始高速解包")
        self.extract_btn.setObjectName("primaryBtn")
        self.extract_btn.clicked.connect(self._on_extract)
        self.cancel_btn = QPushButton("⏹ 取消")
        self.cancel_btn.setObjectName("dangerBtn")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(self.scan_btn)
        btn_row.addWidget(self.extract_btn, 1)
        btn_row.addWidget(self.cancel_btn)
        left_layout.addLayout(btn_row)

        extra_row = QHBoxLayout()
        self.open_out_btn = QPushButton("📂 打开输出目录")
        self.open_out_btn.clicked.connect(self._open_output_dir)
        self.web_btn = QPushButton("🌐 打开 Web Studio")
        self.web_btn.clicked.connect(self._launch_web_studio)
        extra_row.addWidget(self.open_out_btn)
        extra_row.addWidget(self.web_btn)
        left_layout.addLayout(extra_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.status_lbl = QLabel("就绪 — 等待选择游戏目录或封包")
        self.status_lbl.setStyleSheet("color: #8e9bb8; font-size: 12px;")
        left_layout.addWidget(self.progress_bar)
        left_layout.addWidget(self.status_lbl)
        left_layout.addStretch()

        credit_lbl = QLabel("✨ 构建 by 星汐&zejiew")
        credit_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        credit_lbl.setStyleSheet("color: #9aa7c7; font-size: 12px; padding-top: 6px;")
        left_layout.addWidget(credit_lbl)

        # Right preview tabs
        self.tabs = QTabWidget()

        # Tab 1: Virtualized asset table with search/filter + image preview
        assets_tab = QWidget()
        assets_lay = QVBoxLayout(assets_tab)

        filter_bar = QHBoxLayout()
        self.asset_search = QLineEdit()
        self.asset_search.setPlaceholderText("按资源名或路径筛选...")
        self.asset_search.textChanged.connect(self._on_asset_filter_changed)

        self.category_filter = QComboBox()
        self.category_filter.addItem("全部分类", "all")
        for cat in AssetCategory:
            self.category_filter.addItem(cat.label_zh, cat.value)
        self.category_filter.currentIndexChanged.connect(self._on_asset_filter_changed)

        self.asset_count_lbl = QLabel("0 项")
        self.asset_count_lbl.setStyleSheet("color: #8e9bb8; font-size: 12px;")

        filter_bar.addWidget(self.asset_search, 1)
        filter_bar.addWidget(self.category_filter)
        filter_bar.addWidget(self.asset_count_lbl)
        assets_lay.addLayout(filter_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.asset_model = AssetTableModel(self)
        self.asset_proxy = AssetFilterProxyModel(self)
        self.asset_proxy.setSourceModel(self.asset_model)

        self.asset_table = QTableView()
        self.asset_table.setModel(self.asset_proxy)
        self.asset_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.asset_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.asset_table.setSortingEnabled(True)
        self.asset_table.setAlternatingRowColors(False)
        self.asset_table.verticalHeader().setVisible(False)
        self.asset_table.horizontalHeader().setStretchLastSection(True)
        self.asset_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.asset_table.setColumnWidth(0, 210)
        self.asset_table.setColumnWidth(1, 100)
        self.asset_table.setColumnWidth(2, 95)
        self.asset_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.asset_table.customContextMenuRequested.connect(self._show_asset_context_menu)
        self.asset_table.doubleClicked.connect(self._on_asset_double_clicked)
        self.asset_table.selectionModel().selectionChanged.connect(self._on_asset_selected)
        splitter.addWidget(self.asset_table)

        self.preview_label = QLabel("点击左侧列表中的 CG / 立绘 / 背景\n即可在此实时预览高清图像")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumWidth(320)
        self.preview_label.setStyleSheet("background-color: #161c2d; border: 1px solid #2a3552; border-radius: 8px; color: #8e9bb8;")
        splitter.addWidget(self.preview_label)
        splitter.setSizes([520, 340])
        splitter.splitterMoved.connect(lambda *_: self._refresh_preview_pixmap())
        assets_lay.addWidget(splitter, 1)
        self.tabs.addTab(assets_tab, "🖼️ 资源列表与预览")

        # Tab 2: Dialogue script reader
        script_tab = QWidget()
        script_lay = QVBoxLayout(script_tab)
        script_top = QHBoxLayout()
        self.script_search = QLineEdit()
        self.script_search.setPlaceholderText("输入角色名或关键词筛选剧情台词...")
        self.script_search.textChanged.connect(self._filter_script_text)
        self.open_script_btn = QPushButton("打开完整 TXT")
        self.open_script_btn.setEnabled(False)
        self.open_script_btn.clicked.connect(self._open_full_script)
        script_top.addWidget(self.script_search, 1)
        script_top.addWidget(self.open_script_btn)

        self.script_hint_lbl = QLabel("")
        self.script_hint_lbl.setStyleSheet("color: #fbbf24; font-size: 12px;")
        self.script_hint_lbl.setVisible(False)

        self.script_viewer = QTextEdit()
        self.script_viewer.setReadOnly(True)
        self.script_viewer.setPlaceholderText("解包包含剧情脚本的游戏后，提取的干净对话文本将显示在这里...")
        script_lay.addLayout(script_top)
        script_lay.addWidget(self.script_hint_lbl)
        script_lay.addWidget(self.script_viewer, 1)
        self.tabs.addTab(script_tab, "📖 剧情文本阅读器")

        # Tab 3: Supported engines & live diagnostic logs
        eng_tab = QWidget()
        eng_lay = QVBoxLayout(eng_tab)
        eng_splitter = QSplitter(Qt.Orientation.Vertical)

        self.engine_info_view = QTextEdit()
        self.engine_info_view.setReadOnly(True)
        eng_splitter.addWidget(self.engine_info_view)

        log_box = QWidget()
        log_lay = QVBoxLayout(log_box)
        log_lay.setContentsMargins(0, 6, 0, 0)
        log_hdr = QHBoxLayout()
        log_hdr.addWidget(QLabel("实时运行诊断日志"))
        log_hdr.addStretch()
        refresh_eng_btn = QPushButton("刷新引擎状态")
        refresh_eng_btn.clicked.connect(self._populate_engines_tab)
        clear_log_btn = QPushButton("清空日志")
        clear_log_btn.clicked.connect(lambda: self.runtime_log.clear())
        log_hdr.addWidget(refresh_eng_btn)
        log_hdr.addWidget(clear_log_btn)
        self.runtime_log = QTextEdit()
        self.runtime_log.setReadOnly(True)
        self.runtime_log.setPlaceholderText("扫描、解包、加密检测与桥接调用的详细日志将实时显示在此处...")
        log_lay.addLayout(log_hdr)
        log_lay.addWidget(self.runtime_log, 1)
        eng_splitter.addWidget(log_box)
        eng_splitter.setSizes([360, 320])
        eng_lay.addWidget(eng_splitter)
        self.tabs.addTab(eng_tab, "⚙️ 引擎与日志")

        # Tab 4: Advanced settings (persisted via QSettings)
        adv_tab = QWidget()
        adv_lay = QVBoxLayout(adv_tab)
        adv_group = QGroupBox("性能、覆盖与外部工具路径（自动保存）")
        form = QFormLayout(adv_group)
        form.setSpacing(12)

        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 16)
        self.workers_spin.setValue(8)
        form.addRow("并行解包线程数:", self.workers_spin)

        self.chk_overwrite = QCheckBox("覆盖输出目录中已存在的同名文件")
        self.chk_overwrite.setChecked(True)
        form.addRow("同名文件策略:", self.chk_overwrite)

        self.garbro_edit = QLineEdit()
        self.garbro_edit.setPlaceholderText("留空自动探测 PATH / tools/GARbro/GARbro.Console.exe")
        btn_garbro = QPushButton("浏览")
        btn_garbro.clicked.connect(lambda: self._browse_tool_file(self.garbro_edit, "选择 GARbro.Console.exe"))
        garbro_row = QHBoxLayout()
        garbro_row.addWidget(self.garbro_edit, 1)
        garbro_row.addWidget(btn_garbro)
        form.addRow("GARbro CLI 路径:", garbro_row)

        self.ffmpeg_edit = QLineEdit()
        self.ffmpeg_edit.setPlaceholderText("留空自动探测系统 FFmpeg / imageio-ffmpeg")
        btn_ffmpeg = QPushButton("浏览")
        btn_ffmpeg.clicked.connect(lambda: self._browse_tool_file(self.ffmpeg_edit, "选择 FFmpeg 可执行文件"))
        ffmpeg_row = QHBoxLayout()
        ffmpeg_row.addWidget(self.ffmpeg_edit, 1)
        ffmpeg_row.addWidget(btn_ffmpeg)
        form.addRow("FFmpeg 路径:", ffmpeg_row)

        self.plugin_dir_edit = QLineEdit()
        self.plugin_dir_edit.setPlaceholderText("可选：自定义 .py 引擎插件目录")
        btn_plug = QPushButton("选择目录")
        btn_plug.clicked.connect(self._browse_plugin_dir)
        btn_load_plug = QPushButton("立即加载")
        btn_load_plug.clicked.connect(self._reload_external_plugins)
        plug_row = QHBoxLayout()
        plug_row.addWidget(self.plugin_dir_edit, 1)
        plug_row.addWidget(btn_plug)
        plug_row.addWidget(btn_load_plug)
        form.addRow("外部插件目录:", plug_row)

        self.rpgmaker_key_edit = QLineEdit()
        self.rpgmaker_key_edit.setPlaceholderText("可选：32 位 Hex 密钥（找不到 System.json 时手动填写）")
        form.addRow("RPG Maker MV/MZ Key:", self.rpgmaker_key_edit)

        adv_lay.addWidget(adv_group)
        save_btn = QPushButton("💾 保存当前配置")
        save_btn.clicked.connect(self._on_save_settings_clicked)
        adv_lay.addWidget(save_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        adv_lay.addStretch()
        self.tabs.addTab(adv_tab, "🔧 高级配置")

        root.addWidget(left_panel)
        root.addWidget(self.tabs, 1)

    def _attach_log_handler(self) -> None:
        self._log_handler = _QtLogHandler()
        self._log_handler.bridge.log_emitted.connect(self._append_runtime_log)
        root_logger = logging.getLogger(LOGGER_NAME)
        if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
            root_logger.setLevel(logging.INFO)
        root_logger.addHandler(self._log_handler)

    def _append_runtime_log(self, text: str) -> None:
        self.runtime_log.append(text)

    def _load_settings(self) -> None:
        s = self._settings
        out = s.value("output_dir", "")
        if out:
            self.output_edit.setText(str(out))

        def _as_bool(key: str, default: bool) -> bool:
            val = s.value(key, default)
            if isinstance(val, bool):
                return val
            return str(val).lower() in ("true", "1", "yes")

        self.chk_convert_img.setChecked(_as_bool("convert_images", True))
        self.chk_parse_script.setChecked(_as_bool("parse_scripts", True))
        self.chk_organize.setChecked(_as_bool("organize", True))
        self.chk_transcode.setChecked(_as_bool("transcode_video", False))
        self.chk_bridge.setChecked(_as_bool("use_bridge", True))
        self.chk_carver.setChecked(_as_bool("use_carver", True))
        self.chk_overwrite.setChecked(_as_bool("overwrite", True))

        try:
            workers = int(s.value("max_workers", 8))
            self.workers_spin.setValue(max(1, min(workers, 16)))
        except (TypeError, ValueError):
            self.workers_spin.setValue(8)

        saved_cats = s.value("categories", None)
        if isinstance(saved_cats, list) and saved_cats:
            saved_set = set(str(c) for c in saved_cats)
            for cat, chk in self.cat_checks.items():
                chk.setChecked(cat.value in saved_set)

        self.garbro_edit.setText(str(s.value("garbro_path", "") or ""))
        self.ffmpeg_edit.setText(str(s.value("ffmpeg_path", "") or ""))
        self.plugin_dir_edit.setText(str(s.value("plugin_dir", "") or ""))
        self.rpgmaker_key_edit.setText(str(s.value("rpgmaker_key", "") or ""))

        if self.plugin_dir_edit.text().strip():
            pdir = Path(self.plugin_dir_edit.text().strip())
            if pdir.is_dir():
                registry.load_external_plugins(pdir)

    def save_settings(self) -> None:
        s = self._settings
        s.setValue("output_dir", self.output_edit.text().strip())
        s.setValue("convert_images", self.chk_convert_img.isChecked())
        s.setValue("parse_scripts", self.chk_parse_script.isChecked())
        s.setValue("organize", self.chk_organize.isChecked())
        s.setValue("transcode_video", self.chk_transcode.isChecked())
        s.setValue("use_bridge", self.chk_bridge.isChecked())
        s.setValue("use_carver", self.chk_carver.isChecked())
        s.setValue("overwrite", self.chk_overwrite.isChecked())
        s.setValue("max_workers", self.workers_spin.value())
        s.setValue("categories", [cat.value for cat, chk in self.cat_checks.items() if chk.isChecked()])
        s.setValue("garbro_path", self.garbro_edit.text().strip())
        s.setValue("ffmpeg_path", self.ffmpeg_edit.text().strip())
        s.setValue("plugin_dir", self.plugin_dir_edit.text().strip())
        s.setValue("rpgmaker_key", self.rpgmaker_key_edit.text().strip())
        s.sync()

    def _on_save_settings_clicked(self) -> None:
        self.save_settings()
        self._populate_engines_tab()
        self.status_lbl.setText("已保存高级配置")

    def _populate_engines_tab(self) -> None:
        lines = ["=== 已注册内置/外部 Galgame 引擎 ==="]
        for info in registry.list_info():
            mark = "✅" if info.available else f"⚠️ ({info.note})"
            lines.append(f"• {info.name} [{', '.join(info.extensions)}] {mark}\n    {info.description}")
        bridge = ExternalToolBridge(
            garbro_path=self.garbro_edit.text().strip() or None,
            ffmpeg_path=self.ffmpeg_edit.text().strip() or None,
        ).status()
        lines.append("\n=== 外部工具桥接状态 ===")
        lines.append(f"• GARbro CLI: {'已就绪 -> ' + str(bridge['garbro_path']) if bridge['garbro_available'] else '未检测到（可在“高级配置”指定，或放入 tools/GARbro/ 目录）'}")
        lines.append(f"• FFmpeg:     {'已就绪 -> ' + str(bridge['ffmpeg_path']) if bridge['ffmpeg_available'] else '未检测到'}")
        self.engine_info_view.setPlainText("\n".join(lines))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        if urls:
            local_path = urls[0].toLocalFile()
            if local_path:
                self.target_edit.setText(local_path)
                self._on_scan()

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 Galgame 封包文件", "", "All Files (*.*)")
        if path:
            self.target_edit.setText(path)

    def _browse_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择 Galgame 游戏目录")
        if path:
            self.target_edit.setText(path)

    def _browse_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if path:
            self.output_edit.setText(path)

    def _browse_tool_file(self, edit: QLineEdit, title: str) -> None:
        path, _ = QFileDialog.getOpenFileName(self, title, "", "Executables (*.exe);;All Files (*.*)")
        if path:
            edit.setText(path)
            self._populate_engines_tab()

    def _browse_plugin_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择自定义插件目录")
        if path:
            self.plugin_dir_edit.setText(path)
            self._reload_external_plugins()

    def _reload_external_plugins(self) -> None:
        pdir_str = self.plugin_dir_edit.text().strip()
        if not pdir_str:
            return
        count = registry.load_external_plugins(Path(pdir_str))
        self._populate_engines_tab()
        self.status_lbl.setText(f"已从插件目录加载 {count} 个自定义引擎")

    def _open_output_dir(self) -> None:
        out = Path(self.output_edit.text().strip() or "./extracted_output")
        out.mkdir(parents=True, exist_ok=True)
        _open_path_in_os(out, reveal=False)

    def _open_full_script(self) -> None:
        if self._dialogue_txt_path and self._dialogue_txt_path.is_file():
            _open_path_in_os(self._dialogue_txt_path, reveal=False)

    def _launch_web_studio(self) -> None:
        import webbrowser
        from galunpacker.web.server import run_web_server

        if not self._web_started:
            self._web_port = _find_free_port(8765)
            self._web_started = True
            url = f"http://127.0.0.1:{self._web_port}"
            threading.Thread(
                target=run_web_server,
                kwargs={"host": "127.0.0.1", "port": self._web_port, "open_browser": True},
                daemon=True,
            ).start()
            self.status_lbl.setText(f"Web Studio 已启动: {url}")
            logger.info("Web Studio started at %s", url)
        else:
            webbrowser.open(f"http://127.0.0.1:{self._web_port}")

    def _set_busy(self, busy: bool, indeterminate: bool = False) -> None:
        self.scan_btn.setEnabled(not busy)
        self.extract_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy)
        if busy and indeterminate:
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, 100)

    def _update_asset_count_label(self) -> None:
        shown = self.asset_proxy.rowCount()
        total = self.asset_model.rowCount()
        self.asset_count_lbl.setText(f"{shown} / {total} 项" if shown != total else f"{total} 项")

    def _on_asset_filter_changed(self) -> None:
        self.asset_proxy.set_search_query(self.asset_search.text())
        self.asset_proxy.set_category_filter(str(self.category_filter.currentData() or "all"))
        self._update_asset_count_label()

    def _on_cancel(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.cancel_btn.setEnabled(False)
            self.status_lbl.setText("正在取消当前任务...")

    def _on_scan(self) -> None:
        target = self.target_edit.text().strip()
        if not target:
            QMessageBox.warning(self, "提示", "请先选择游戏目录或封包文件")
            return
        if (self._scan_worker and self._scan_worker.isRunning()) or (self._worker and self._worker.isRunning()):
            return

        self._cancel_event = threading.Event()
        self._set_busy(True, indeterminate=True)
        self.status_lbl.setText("正在异步扫描游戏目录与封包...")
        logger.info("Scanning target: %s", target)

        self._scan_worker = ScanWorker(target, self.chk_carver.isChecked(), self._cancel_event)
        self._scan_worker.finished_sig.connect(self._on_scan_finished)
        self._scan_worker.error_sig.connect(self._on_scan_error)
        self._scan_worker.start()

    def _on_scan_finished(self, res: ScanResult) -> None:
        self._set_busy(False)
        self.progress_bar.setValue(100)
        self.status_lbl.setText(f"扫描完成：{', '.join(res.detected_engines) or '未识别'} | 共 {res.total_entries} 个资源")
        for w in res.warnings:
            logger.warning(w)
        rows: List[AssetRow] = [
            (item["name"], item["category"], item["category_zh"], f"{item['size'] / 1024:.1f} KB", item["archive"])
            for item in res.entries_preview
        ]
        self.asset_model.set_rows(rows)
        self._update_asset_count_label()

    def _on_scan_error(self, err: str) -> None:
        self._set_busy(False)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("扫描失败")
        logger.error("Scan failed: %s", err)
        QMessageBox.critical(self, "扫描失败", err)

    def _on_extract(self) -> None:
        target = self.target_edit.text().strip()
        output = self.output_edit.text().strip()
        if not target:
            QMessageBox.warning(self, "提示", "请先选择游戏目录或封包文件")
            return
        if (self._scan_worker and self._scan_worker.isRunning()) or (self._worker and self._worker.isRunning()):
            return

        self.save_settings()
        selected_cats = [cat for cat, chk in self.cat_checks.items() if chk.isChecked()]
        opts = ExtractOptions(
            output_dir=output or "./extracted_output",
            categories=selected_cats or None,
            convert_images=self.chk_convert_img.isChecked(),
            parse_scripts=self.chk_parse_script.isChecked(),
            transcode_video=self.chk_transcode.isChecked(),
            organize_by_category=self.chk_organize.isChecked(),
            use_external_bridge=self.chk_bridge.isChecked(),
            use_carver_fallback=self.chk_carver.isChecked(),
            max_workers=self.workers_spin.value(),
            overwrite=self.chk_overwrite.isChecked(),
            garbro_path=self.garbro_edit.text().strip() or None,
            ffmpeg_path=self.ffmpeg_edit.text().strip() or None,
            rpgmaker_key=self.rpgmaker_key_edit.text().strip() or None,
        )

        self._cancel_event = threading.Event()
        self._set_busy(True, indeterminate=False)
        self.progress_bar.setValue(0)
        self._worker = ExtractWorker(target, opts, self._cancel_event)
        self._worker.progress_sig.connect(self._on_progress)
        self._worker.finished_sig.connect(self._on_finished)
        self._worker.error_sig.connect(self._on_error)
        self._worker.start()

    def _on_progress(self, current: int, total: int, message: str) -> None:
        pct = int((current / max(total, 1)) * 100)
        self.progress_bar.setValue(pct)
        self.status_lbl.setText(message)

    def _on_finished(self, result: ExtractResult) -> None:
        self._set_busy(False)
        self.progress_bar.setValue(100 if not result.cancelled else self.progress_bar.value())
        self._last_result = result
        if result.cancelled:
            self.status_lbl.setText(f"已取消解包（已提取 {len(result.assets)} 个资源，耗时 {result.elapsed_seconds:.2f}s）")
        else:
            self.status_lbl.setText(f"✓ 解包完成！提取 {len(result.assets)} 个资源，耗时 {result.elapsed_seconds:.2f}s")

        rows: List[AssetRow] = []
        for asset in result.assets:
            cat_label = asset.category.label_zh
            if asset.subcategory:
                cat_label = f"{cat_label} ({asset.subcategory.upper()})"
            info = f"{asset.width}×{asset.height}" if asset.width and asset.height else f"{asset.size / 1024:.1f} KB"
            rows.append((asset.original_name, asset.category.value, cat_label, info, asset.output_path))
        self.asset_model.set_rows(rows)
        self._update_asset_count_label()

        if result.script_export_txt and Path(result.script_export_txt).is_file():
            self._dialogue_txt_path = Path(result.script_export_txt)
            self._full_dialogue_text = self._dialogue_txt_path.read_text(encoding="utf-8")
            self.open_script_btn.setEnabled(True)
            if len(self._full_dialogue_text) > _MAX_SCRIPT_PREVIEW_CHARS:
                self.script_hint_lbl.setText(
                    f"剧情文本较长（共 {len(self._full_dialogue_text):,} 字符），当前预览前 {_MAX_SCRIPT_PREVIEW_CHARS:,} 字符，可点击右侧按钮打开完整 TXT"
                )
                self.script_hint_lbl.setVisible(True)
            else:
                self.script_hint_lbl.setVisible(False)
            self.script_viewer.setPlainText(self._full_dialogue_text[:_MAX_SCRIPT_PREVIEW_CHARS])
        else:
            self._dialogue_txt_path = None
            self.open_script_btn.setEnabled(False)
            self.script_hint_lbl.setVisible(False)

    def _on_error(self, err: str) -> None:
        self._set_busy(False)
        logger.error("Extraction error: %s", err)
        QMessageBox.critical(self, "解包失败", err)

    def _selected_asset_row(self) -> Optional[AssetRow]:
        sel = self.asset_table.selectionModel().selectedRows()
        if not sel:
            return None
        src_idx = self.asset_proxy.mapToSource(sel[0])
        return self.asset_model.get_row(src_idx.row())

    def _show_asset_context_menu(self, pos: QPoint) -> None:
        idx = self.asset_table.indexAt(pos)
        if not idx.isValid():
            return
        src_idx = self.asset_proxy.mapToSource(idx)
        row = self.asset_model.get_row(src_idx.row())
        if not row:
            return
        file_path = Path(row[4])
        menu = QMenu(self)
        act_open = QAction("打开文件", self)
        act_reveal = QAction("在文件夹中定位", self)
        act_copy = QAction("复制路径", self)

        act_open.setEnabled(file_path.is_file())
        act_reveal.setEnabled(file_path.exists())
        act_open.triggered.connect(lambda: _open_path_in_os(file_path, reveal=False))
        act_reveal.triggered.connect(lambda: _open_path_in_os(file_path, reveal=True))
        act_copy.triggered.connect(lambda: QApplication.clipboard().setText(str(file_path)))

        menu.addAction(act_open)
        menu.addAction(act_reveal)
        menu.addSeparator()
        menu.addAction(act_copy)
        menu.exec(self.asset_table.viewport().mapToGlobal(pos))

    def _on_asset_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        row = self.asset_model.get_row(self.asset_proxy.mapToSource(index).row())
        if row:
            file_path = Path(row[4])
            if file_path.is_file():
                _open_path_in_os(file_path, reveal=False)

    def _refresh_preview_pixmap(self) -> None:
        if self._current_preview_pixmap is None or self._current_preview_pixmap.isNull():
            return
        w = max(64, self.preview_label.width() - 16)
        h = max(64, self.preview_label.height() - 16)
        scaled = self._current_preview_pixmap.scaled(
            w,
            h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview_label.setPixmap(scaled)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._refresh_preview_pixmap()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.save_settings()
        if self._cancel_event is not None:
            self._cancel_event.set()
        for worker in (self._scan_worker, self._worker):
            if worker is not None and worker.isRunning():
                worker.wait(1500)
        root_logger = logging.getLogger(LOGGER_NAME)
        if hasattr(self, "_log_handler") and self._log_handler in root_logger.handlers:
            root_logger.removeHandler(self._log_handler)
        super().closeEvent(event)

    def _on_asset_selected(self) -> None:
        row = self._selected_asset_row()
        if not row:
            return
        file_path = Path(row[4])
        if file_path.is_file() and file_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
            pix = QPixmap(str(file_path))
            if not pix.isNull():
                self._current_preview_pixmap = pix
                self._refresh_preview_pixmap()
                return
        self._current_preview_pixmap = None
        self.preview_label.setText(f"文件: {file_path.name}\n(非图像资源或尚未解包)")

    def _filter_script_text(self, query: str) -> None:
        if not self._full_dialogue_text:
            return
        q = query.strip().lower()
        if not q:
            self.script_viewer.setPlainText(self._full_dialogue_text[:_MAX_SCRIPT_PREVIEW_CHARS])
            return
        matched = [line for line in self._full_dialogue_text.splitlines() if q in line.lower()]
        self.script_viewer.setPlainText("\n".join(matched[:5000]))


def run_desktop_gui() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyleSheet(DARK_QSS)
    icon_path = _resolve_icon_path()
    if icon_path:
        app.setWindowIcon(QIcon(str(icon_path)))
    win = GalUnpackerMainWindow()
    win.show()
    sys.exit(app.exec())
