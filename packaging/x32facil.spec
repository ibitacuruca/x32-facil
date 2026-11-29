# -*- mode: python ; coding: utf-8 -*-
# Gera dist/X32Facil/X32Facil.exe (pasta única, sem precisar instalar Python).
# Uso (na raiz do repositório):  pyinstaller packaging/x32facil.spec --noconfirm
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

a = Analysis(
    [os.path.join(ROOT, "app.py")],
    pathex=[ROOT],
    datas=[
        (os.path.join(ROOT, "web"), "web"),
        (os.path.join(ROOT, "presets_canais.json"), "."),
        (os.path.join(ROOT, "config.exemplo.json"), "."),
        (os.path.join(ROOT, "modelos"), "modelos"),
    ],
    hiddenimports=["automix", "multicanal", "gravacao", "voz", "reproducao", "versao",
                   "scipy.signal", "sounddevice", "soundfile", "onnxruntime"],
    excludes=["tkinter", "matplotlib", "PIL", "pytest", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="X32Facil",
    console=True,  # a janela preta mostra o que está acontecendo; fechar = sair
    icon=os.path.join(SPECPATH, "icone.ico"),
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="X32Facil", upx=False)
