# -*- mode: python ; coding: utf-8 -*-

_UNUSED_QT_MODULES = [
    'PySide6.Qt3DAnimation', 'PySide6.Qt3DCore', 'PySide6.Qt3DExtras',
    'PySide6.Qt3DInput', 'PySide6.Qt3DLogic', 'PySide6.Qt3DRender',
    'PySide6.QtBluetooth', 'PySide6.QtCharts', 'PySide6.QtConcurrent',
    'PySide6.QtDataVisualization', 'PySide6.QtDBus', 'PySide6.QtDesigner',
    'PySide6.QtGraphs', 'PySide6.QtGraphsWidgets', 'PySide6.QtHelp',
    'PySide6.QtHttpServer', 'PySide6.QtLocation', 'PySide6.QtMultimedia',
    'PySide6.QtMultimediaWidgets', 'PySide6.QtNetwork', 'PySide6.QtNetworkAuth',
    'PySide6.QtNfc', 'PySide6.QtOpenGL', 'PySide6.QtOpenGLWidgets',
    'PySide6.QtPdf', 'PySide6.QtPdfWidgets', 'PySide6.QtPositioning',
    'PySide6.QtPrintSupport', 'PySide6.QtQml', 'PySide6.QtQuick',
    'PySide6.QtQuick3D', 'PySide6.QtQuickControls2', 'PySide6.QtQuickWidgets',
    'PySide6.QtRemoteObjects', 'PySide6.QtScxml', 'PySide6.QtSensors',
    'PySide6.QtSerialBus', 'PySide6.QtSerialPort', 'PySide6.QtSpatialAudio',
    'PySide6.QtSql', 'PySide6.QtStateMachine', 'PySide6.QtSvg',
    'PySide6.QtSvgWidgets', 'PySide6.QtTest', 'PySide6.QtTextToSpeech',
    'PySide6.QtUiTools', 'PySide6.QtVirtualKeyboard', 'PySide6.QtWebChannel',
    'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineQuick',
    'PySide6.QtWebEngineWidgets', 'PySide6.QtWebSockets', 'PySide6.QtXml',
]

_UNUSED_ML_MODULES = [
    'torch', 'scipy', 'matplotlib', 'pandas', 'numpy', 'sklearn', 'cv2',
    'onnxruntime', 'streamlit', 'diffusers', 'sympy', 'statsmodels', 'av',
    'faster_whisper', 'ctranslate2', 'transformers', 'huggingface_hub',
    'tkinter', 'pytest', 'IPython', 'jupyter',
]

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('galunpacker/web/static', 'galunpacker/web/static'),
        ('assets/app_icon.ico', 'assets'),
    ],
    hiddenimports=[
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
        'python_multipart',
        'multipart',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_UNUSED_QT_MODULES + _UNUSED_ML_MODULES,
    noarchive=False,
    optimize=1,
)

# Trim unneeded Qt software OpenGL/D3D/network/translation bloat from binaries & datas
_DROP_BINARY_FRAGMENTS = (
    'opengl32sw.dll',
    'd3dcompiler_',
    'qt6network.dll',
    'qt6qml',
    'qt6quick',
    'qt6opengl',
    'qt6pdf',
    'qt6svg',
    'qt6virtualkeyboard',
    'qt6multimedia',
    'qt6sql',
    'qt6websockets',
    'qt6webchannel',
)
a.binaries = [
    b for b in a.binaries
    if not any(frag in b[0].lower() for frag in _DROP_BINARY_FRAGMENTS)
]
a.datas = [
    d for d in a.datas
    if 'pyside6\\translations\\' not in d[0].lower()
    and 'pyside6/translations/' not in d[0].lower()
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='GalUnpacker',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/app_icon.ico'],
)
