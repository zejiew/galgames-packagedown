"""Native PySide6 Desktop GUI for GalUnpacker."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from galunpacker.bridges.external_tools import ExternalToolBridge
from galunpacker.core.extractor import extract_target, scan_target
from galunpacker.core.models import AssetCategory, ExtractOptions, ExtractResult, ProgressEvent
from galunpacker.core.registry import registry
from galunpacker.engines import register_builtin_engines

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
QLineEdit, QTextEdit, QTableWidget {
    background-color: #161c2d;
    border: 1px solid #2a3552;
    border-radius: 6px;
    padding: 6px;
    color: #eef2ff;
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


class ExtractWorker(QThread):
    progress_sig = Signal(int, int, str)
    finished_sig = Signal(object)
    error_sig = Signal(str)

    def __init__(self, target_path: str, options: ExtractOptions) -> None:
        super().__init__()
        self.target_path = target_path
        self.options = options

    def run(self) -> None:
        try:
            def on_prog(ev: ProgressEvent) -> None:
                self.progress_sig.emit(ev.current, ev.total, ev.message)

            res = extract_target(self.target_path, self.options, progress_cb=on_prog)
            self.finished_sig.emit(res)
        except Exception as exc:
            self.error_sig.emit(str(exc))


class GalUnpackerMainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("GalUnpacker — 万用 Galgame 解包器 (桌面版)")
        self.resize(1280, 820)
        self.setAcceptDrops(True)
        self._worker: Optional[ExtractWorker] = None
        self._last_result: Optional[ExtractResult] = None
        self._full_dialogue_text: str = ""

        register_builtin_engines()
        self._build_ui()
        self._populate_engines_tab()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)

        # Left control column
        left_panel = QWidget()
        left_panel.setFixedWidth(410)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)

        title_lbl = QLabel("🎮 GalUnpacker 万用解包器")
        title_lbl.setStyleSheet("font-size: 18px; font-weight: bold; color: #ffffff;")
        sub_lbl = QLabel("直接拖入游戏文件夹或封包（.xp3 / .rpa / .pfs / .arc 等）")
        sub_lbl.setStyleSheet("color: #8e9bb8; font-size: 12px;")
        left_layout.addWidget(title_lbl)
        left_layout.addWidget(sub_lbl)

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
        self.chk_convert_img = QCheckBox("自动将 TLG / BMP / TGA / WebP 转为 PNG")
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
        btn_row.addWidget(self.scan_btn)
        btn_row.addWidget(self.extract_btn)
        left_layout.addLayout(btn_row)

        self.open_out_btn = QPushButton("📂 打开输出目录")
        self.open_out_btn.clicked.connect(self._open_output_dir)
        left_layout.addWidget(self.open_out_btn)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.status_lbl = QLabel("就绪 — 等待选择游戏目录或封包")
        self.status_lbl.setStyleSheet("color: #8e9bb8; font-size: 12px;")
        left_layout.addWidget(self.progress_bar)
        left_layout.addWidget(self.status_lbl)
        left_layout.addStretch()

        # Right preview tabs
        self.tabs = QTabWidget()

        # Tab 1: Extracted assets table + image preview
        assets_tab = QWidget()
        assets_lay = QVBoxLayout(assets_tab)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.asset_table = QTableWidget(0, 4)
        self.asset_table.setHorizontalHeaderLabels(["资源名", "分类", "尺寸/信息", "输出路径"])
        self.asset_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.asset_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.asset_table.itemSelectionChanged.connect(self._on_asset_selected)
        splitter.addWidget(self.asset_table)

        self.preview_label = QLabel("点击左侧列表中的 CG / 立绘 / 背景\n即可在此实时预览高清图像")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumWidth(340)
        self.preview_label.setStyleSheet("background-color: #161c2d; border: 1px solid #2a3552; border-radius: 8px; color: #8e9bb8;")
        splitter.addWidget(self.preview_label)
        splitter.setSizes([500, 360])
        assets_lay.addWidget(splitter)
        self.tabs.addTab(assets_tab, "🖼️ 资源列表与预览")

        # Tab 2: Dialogue script reader
        script_tab = QWidget()
        script_lay = QVBoxLayout(script_tab)
        self.script_search = QLineEdit()
        self.script_search.setPlaceholderText("输入角色名或关键词筛选剧情台词...")
        self.script_search.textChanged.connect(self._filter_script_text)
        self.script_viewer = QTextEdit()
        self.script_viewer.setReadOnly(True)
        self.script_viewer.setPlaceholderText("解包包含剧情脚本的游戏后，提取的干净对话文本将显示在这里...")
        script_lay.addWidget(self.script_search)
        script_lay.addWidget(self.script_viewer)
        self.tabs.addTab(script_tab, "📖 剧情文本阅读器")

        # Tab 3: Supported engines & bridge status
        self.engine_log = QTextEdit()
        self.engine_log.setReadOnly(True)
        self.tabs.addTab(self.engine_log, "⚙️ 引擎列表与日志")

        root.addWidget(left_panel)
        root.addWidget(self.tabs, 1)

    def _populate_engines_tab(self) -> None:
        lines = ["=== 已注册内置 Galgame 引擎 ==="]
        for info in registry.list_info():
            mark = "✅" if info.available else f"⚠️ ({info.note})"
            lines.append(f"• {info.name} [{', '.join(info.extensions)}] {mark}\n    {info.description}")
        bridge = ExternalToolBridge().status()
        lines.append("\n=== 外部工具桥接状态 ===")
        lines.append(f"• GARbro CLI: {'已就绪 -> ' + str(bridge['garbro_path']) if bridge['garbro_available'] else '未检测到（可将 GARbro.Console.exe 放入 tools/GARbro/ 目录）'}")
        lines.append(f"• FFmpeg:     {'已就绪 -> ' + str(bridge['ffmpeg_path']) if bridge['ffmpeg_available'] else '未检测到'}")
        self.engine_log.setPlainText("\n".join(lines))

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

    def _open_output_dir(self) -> None:
        out = Path(self.output_edit.text().strip())
        out.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(out))

    def _on_scan(self) -> None:
        target = self.target_edit.text().strip()
        if not target:
            QMessageBox.warning(self, "提示", "请先选择游戏目录或封包文件")
            return
        res = scan_target(target, allow_carver=self.chk_carver.isChecked())
        self.status_lbl.setText(f"扫描完成：{', '.join(res.detected_engines) or '未识别'} | 共 {res.total_entries} 个资源")
        self.asset_table.setRowCount(0)
        for item in res.entries_preview:
            row = self.asset_table.rowCount()
            self.asset_table.insertRow(row)
            self.asset_table.setItem(row, 0, QTableWidgetItem(item["name"]))
            self.asset_table.setItem(row, 1, QTableWidgetItem(item["category_zh"]))
            self.asset_table.setItem(row, 2, QTableWidgetItem(f"{item['size'] / 1024:.1f} KB"))
            self.asset_table.setItem(row, 3, QTableWidgetItem(item["archive"]))
        self.asset_table.resizeColumnsToContents()

    def _on_extract(self) -> None:
        target = self.target_edit.text().strip()
        output = self.output_edit.text().strip()
        if not target:
            QMessageBox.warning(self, "提示", "请先选择游戏目录或封包文件")
            return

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
        )

        self.extract_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self._worker = ExtractWorker(target, opts)
        self._worker.progress_sig.connect(self._on_progress)
        self._worker.finished_sig.connect(self._on_finished)
        self._worker.error_sig.connect(self._on_error)
        self._worker.start()

    def _on_progress(self, current: int, total: int, message: str) -> None:
        pct = int((current / max(total, 1)) * 100)
        self.progress_bar.setValue(pct)
        self.status_lbl.setText(message)

    def _on_finished(self, result: ExtractResult) -> None:
        self.extract_btn.setEnabled(True)
        self.progress_bar.setValue(100)
        self._last_result = result
        self.status_lbl.setText(f"✓ 解包完成！提取 {len(result.assets)} 个资源，耗时 {result.elapsed_seconds:.2f}s")

        self.asset_table.setRowCount(0)
        for asset in result.assets:
            row = self.asset_table.rowCount()
            self.asset_table.insertRow(row)
            self.asset_table.setItem(row, 0, QTableWidgetItem(asset.original_name))
            self.asset_table.setItem(row, 1, QTableWidgetItem(asset.category.label_zh))
            info = f"{asset.width}×{asset.height}" if asset.width and asset.height else f"{asset.size / 1024:.1f} KB"
            self.asset_table.setItem(row, 2, QTableWidgetItem(info))
            self.asset_table.setItem(row, 3, QTableWidgetItem(asset.output_path))
        self.asset_table.resizeColumnsToContents()

        if result.script_export_txt and Path(result.script_export_txt).is_file():
            self._full_dialogue_text = Path(result.script_export_txt).read_text(encoding="utf-8")
            self.script_viewer.setPlainText(self._full_dialogue_text[:200000])

    def _on_error(self, err: str) -> None:
        self.extract_btn.setEnabled(True)
        QMessageBox.critical(self, "解包失败", err)

    def _on_asset_selected(self) -> None:
        rows = self.asset_table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        path_item = self.asset_table.item(row, 3)
        if not path_item:
            return
        file_path = Path(path_item.text())
        if file_path.is_file() and file_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
            pix = QPixmap(str(file_path))
            if not pix.isNull():
                scaled = pix.scaled(
                    self.preview_label.width() - 16,
                    self.preview_label.height() - 16,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.preview_label.setPixmap(scaled)
                return
        self.preview_label.setText(f"文件: {file_path.name}\n(非图像资源或尚未解包)")

    def _filter_script_text(self, query: str) -> None:
        if not self._full_dialogue_text:
            return
        q = query.strip().lower()
        if not q:
            self.script_viewer.setPlainText(self._full_dialogue_text[:200000])
            return
        matched = [line for line in self._full_dialogue_text.splitlines() if q in line.lower()]
        self.script_viewer.setPlainText("\n".join(matched[:5000]))


def run_desktop_gui() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyleSheet(DARK_QSS)
    win = GalUnpackerMainWindow()
    win.show()
    sys.exit(app.exec())
