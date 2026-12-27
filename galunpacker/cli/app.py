"""Rich + Typer CLI interface for GalUnpacker."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

import typer
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.table import Table

from galunpacker.bridges.external_tools import ExternalToolBridge
from galunpacker.core.extractor import extract_target, scan_target
from galunpacker.core.logging_utils import configure_cli_logging
from galunpacker.core.models import AssetCategory, ExtractOptions, ProgressEvent
from galunpacker.core.registry import registry
from galunpacker.engines import register_builtin_engines

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

app = typer.Typer(
    name="galunpacker",
    help="Galgame 万用解包器 — 解析并提取 CG、立绘、背景、OP/ED、音频与剧情文本",
    add_completion=False,
)
console = Console(legacy_windows=False)
err_console = Console(stderr=True, legacy_windows=False)


def _init_engines(plugin_dir: Optional[Path]) -> None:
    register_builtin_engines(extra_plugin_dir=plugin_dir)


def _parse_categories(category: Optional[List[str]]) -> Optional[List[AssetCategory]]:
    if not category:
        return None
    valid = ", ".join(c.value for c in AssetCategory)
    parsed: List[AssetCategory] = []
    for raw in category:
        try:
            parsed.append(AssetCategory(raw.strip().lower()))
        except ValueError:
            err_console.print(f"[red]错误：无效的资源分类 '{raw}'，可选值：{valid}[/red]")
            raise typer.Exit(code=2)
    return parsed


@app.command("engines")
def list_engines(
    plugin_dir: Optional[Path] = typer.Option(None, "--plugin-dir", help="加载指定目录中的自定义引擎插件 (.py)"),
    garbro_path: Optional[str] = typer.Option(None, "--garbro-path", help="指定 GARbro.Console.exe 路径"),
    ffmpeg_path: Optional[str] = typer.Option(None, "--ffmpeg-path", help="指定 FFmpeg 可执行文件路径"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出结果"),
) -> None:
    """列出所有内置引擎解析器及外部桥接工具状态。"""
    _init_engines(plugin_dir)
    infos = registry.list_info()
    bridge = ExternalToolBridge(garbro_path=garbro_path, ffmpeg_path=ffmpeg_path).status()

    if as_json:
        payload = {
            "engines": [
                {
                    "id": info.id,
                    "name": info.name,
                    "extensions": info.extensions,
                    "description": info.description,
                    "priority": info.priority,
                    "available": info.available,
                    "note": info.note,
                }
                for info in infos
            ],
            "bridge": bridge,
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    table = Table(title="已注册 Galgame 引擎解析器")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("引擎名称", style="bold magenta")
    table.add_column("扩展名", style="green")
    table.add_column("状态", style="yellow")
    table.add_column("说明")

    for info in infos:
        status = "可用" if info.available else f"未启用 ({info.note})"
        table.add_row(info.id, info.name, ", ".join(info.extensions), status, info.description)
    console.print(table)

    console.print("\n[bold cyan]外部桥接工具状态：[/bold cyan]")
    console.print(f"  - GARbro CLI: {'[green]已就绪[/green] (' + str(bridge['garbro_path']) + ')' if bridge['garbro_available'] else '[dim]未检测到（可选，用于冷门加密引擎）[/dim]'}")
    console.print(f"  - FFmpeg:     {'[green]已就绪[/green] (' + str(bridge['ffmpeg_path']) + ')' if bridge['ffmpeg_available'] else '[dim]未检测到（可选，用于视频转码）[/dim]'}")


@app.command("inspect")
def inspect_cmd(
    target: str = typer.Argument(..., help="游戏安装目录或单个封包文件路径"),
    carver: bool = typer.Option(True, "--carver/--no-carver", help="是否启用通用二进制特征兜底扫描"),
    plugin_dir: Optional[Path] = typer.Option(None, "--plugin-dir", help="加载自定义引擎插件目录"),
    max_preview: int = typer.Option(200, "--max-preview", min=1, max=5000, help="最多返回的预览条目数"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出扫描结果"),
    verbose: bool = typer.Option(False, "-v", "--verbose", help="输出详细调试日志到 stderr"),
) -> None:
    """扫描游戏目录或封包文件，识别引擎与内部资源列表。"""
    configure_cli_logging(verbose=verbose)
    _init_engines(plugin_dir)
    res = scan_target(target, allow_carver=carver, max_preview=max_preview)

    cat_preview_counts: Dict[str, int] = {}
    for entry in res.entries_preview:
        k = entry["category"]
        cat_preview_counts[k] = cat_preview_counts.get(k, 0) + 1

    if as_json:
        payload = {
            "target_path": res.target_path,
            "detected_engines": res.detected_engines,
            "archive_files": res.archive_files,
            "total_entries": res.total_entries,
            "total_size": res.total_size,
            "preview_category_counts": cat_preview_counts,
            "entries_preview": res.entries_preview,
            "warnings": res.warnings,
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if res.warnings:
        for w in res.warnings:
            console.print(f"[yellow][!] {w}[/yellow]")

    console.print(f"[bold green]目标路径:[/bold green] {res.target_path}")
    console.print(f"[bold green]识别引擎:[/bold green] {', '.join(res.detected_engines) or '未识别'}")
    console.print(f"[bold green]总资源数:[/bold green] {res.total_entries} 个 ({res.total_size / (1024 * 1024):.2f} MB)\n")

    if res.archive_files:
        t = Table(title="发现的封包 / 资源源")
        t.add_column("名称", style="cyan")
        t.add_column("引擎", style="magenta")
        t.add_column("条目数", justify="right")
        t.add_column("大小", justify="right")
        for arc in res.archive_files:
            t.add_row(arc["name"], arc["engine_name"], str(arc["entry_count"]), f"{arc['size'] / 1024:.1f} KB")
        console.print(t)

    if cat_preview_counts:
        summary = ", ".join(f"{AssetCategory(k).label_zh}: {v}" for k, v in sorted(cat_preview_counts.items()))
        console.print(f"\n[bold cyan]预览分类分布（前 {len(res.entries_preview)} 条）:[/bold cyan] {summary}")


@app.command("extract")
def extract_cmd(
    target: str = typer.Argument(..., help="游戏安装目录或单个封包文件路径"),
    output: str = typer.Option("./output", "-o", "--output", help="输出目录"),
    category: Optional[List[str]] = typer.Option(
        None,
        "-c",
        "--category",
        help="仅提取指定分类（可多选）: cg, sprite, bg, video, audio, script, ui, other",
    ),
    convert_images: bool = typer.Option(True, "--convert-images/--no-convert-images", help="自动将 TLG/BMP/TGA/WebP 等转换为 PNG"),
    parse_scripts: bool = typer.Option(True, "--parse-scripts/--no-parse-scripts", help="自动解析剧情文本并导出 TXT/JSON"),
    transcode_video: bool = typer.Option(False, "--transcode-video/--no-transcode-video", help="使用 FFmpeg 将老旧视频转码为 MP4"),
    organize: bool = typer.Option(True, "--organize/--no-organize", help="按分类子目录保存（cg/ sprite/ bg/ video/ audio/ script/）"),
    bridge: bool = typer.Option(True, "--bridge/--no-bridge", help="启用 GARbro 外部引擎兜底桥接"),
    carver: bool = typer.Option(True, "--carver/--no-carver", help="启用通用二进制特征兜底扫描"),
    overwrite: bool = typer.Option(True, "--overwrite/--no-overwrite", help="是否覆盖已存在的同名输出文件"),
    workers: int = typer.Option(8, "-w", "--workers", min=1, max=16, help="并行工作线程数"),
    plugin_dir: Optional[Path] = typer.Option(None, "--plugin-dir", help="加载自定义引擎插件目录 (.py)"),
    garbro_path: Optional[str] = typer.Option(None, "--garbro-path", help="指定 GARbro.Console.exe 路径"),
    ffmpeg_path: Optional[str] = typer.Option(None, "--ffmpeg-path", help="指定 FFmpeg 可执行文件路径"),
    rpgmaker_key: Optional[str] = typer.Option(None, "--rpgmaker-key", help="RPG Maker MV/MZ 32位 Hex 解密密钥"),
    as_json: bool = typer.Option(False, "--json", help="静默模式并以 JSON 输出完整解包报告"),
    verbose: bool = typer.Option(False, "-v", "--verbose", help="输出详细调试日志到 stderr"),
) -> None:
    """高速解包并自动分类提取 Galgame 资源。"""
    configure_cli_logging(verbose=verbose)
    _init_engines(plugin_dir)
    cats = _parse_categories(category)

    opts = ExtractOptions(
        output_dir=output,
        categories=cats,
        convert_images=convert_images,
        parse_scripts=parse_scripts,
        transcode_video=transcode_video,
        organize_by_category=organize,
        use_external_bridge=bridge,
        use_carver_fallback=carver,
        max_workers=workers,
        overwrite=overwrite,
        garbro_path=garbro_path,
        ffmpeg_path=ffmpeg_path,
        rpgmaker_key=rpgmaker_key,
    )

    if as_json:
        result = extract_target(target, opts)
        typer.echo(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task_id = progress.add_task("准备解包...", total=100)

        def on_progress(ev: ProgressEvent) -> None:
            pct = int((ev.current / max(ev.total, 1)) * 100)
            progress.update(task_id, completed=pct, description=ev.message)

        result = extract_target(target, opts, progress_cb=on_progress)

    console.print(f"\n[bold green][OK] 解包完成！[/bold green] 耗时 [cyan]{result.elapsed_seconds:.2f}s[/cyan]，输出目录：[underline]{result.output_dir}[/underline]")
    console.print(f"使用引擎: {', '.join(result.engines_used) or '无'}")

    t = Table(title="分类提取统计")
    t.add_column("资源分类", style="magenta")
    t.add_column("提取数量", justify="right", style="green")
    for cat in AssetCategory:
        cnt = result.category_counts.get(cat.value, 0)
        if cnt:
            t.add_row(f"{cat.label_zh} ({cat.value})", str(cnt))
    console.print(t)

    if result.total_dialogue_lines:
        console.print(f"[bold cyan]剧情文本提取:[/bold cyan] 共 {result.total_dialogue_lines} 条对话")
        console.print(f"  TXT:  {result.script_export_txt}")
        console.print(f"  JSON: {result.script_export_json}")

    if result.errors:
        console.print(f"\n[yellow]共有 {len(result.errors)} 条警告/错误：[/yellow]")
        for err in result.errors[:10]:
            console.print(f"  [red]- {err}[/red]")


@app.command("web")
def web_cmd(
    host: str = typer.Option("127.0.0.1", help="监听地址"),
    port: int = typer.Option(8765, help="监听端口"),
    open_browser: bool = typer.Option(True, help="启动后自动打开浏览器"),
    plugin_dir: Optional[Path] = typer.Option(None, "--plugin-dir", help="加载自定义引擎插件目录 (.py)"),
) -> None:
    """启动现代桌面 Web GUI 界面。"""
    _init_engines(plugin_dir)
    from galunpacker.web.server import run_web_server

    run_web_server(host=host, port=port, open_browser=open_browser)


@app.command("gui")
def gui_cmd(
    plugin_dir: Optional[Path] = typer.Option(None, "--plugin-dir", help="加载自定义引擎插件目录 (.py)"),
) -> None:
    """启动原生 PySide6 桌面独立窗口界面。"""
    _init_engines(plugin_dir)
    from galunpacker.gui.main_window import run_desktop_gui

    run_desktop_gui()


def main() -> None:
    app()


if __name__ == "__main__":
    main()
