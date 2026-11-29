# -*- mode: python ; coding: utf-8 -*-
# Gera dist/X32Facil/X32Facil.exe (pasta única, sem precisar instalar Python).
# Uso (na raiz do repositório):  pyinstaller packaging/x32facil.spec --noconfirm
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

# informações de versão no .exe (Propriedades → Detalhes); também ajudam antivírus a
# não tratar o programa como "desconhecido sem identificação"
import re as _re
_ver = _re.search(r'"([^"]+)"', open(os.path.join(ROOT, "versao.py"), encoding="utf-8").read()).group(1)
_nums = tuple(int(n) for n in (_re.findall(r"\d+", _ver) + ["0"] * 4)[:4])
from PyInstaller.utils.win32.versioninfo import (VSVersionInfo, FixedFileInfo, StringFileInfo,
                                                 StringTable, StringStruct, VarFileInfo, VarStruct)
VERSION_INFO = VSVersionInfo(
    ffi=FixedFileInfo(filevers=_nums, prodvers=_nums),
    kids=[
        StringFileInfo([StringTable("041604B0", [
            StringStruct("CompanyName", "Igreja Batista Itacuruçá"),
            StringStruct("FileDescription", "X32 Fácil — painel da mesa X32 da transmissão"),
            StringStruct("FileVersion", _ver),
            StringStruct("InternalName", "X32Facil"),
            StringStruct("OriginalFilename", "X32Facil.exe"),
            StringStruct("ProductName", "X32 Fácil"),
            StringStruct("ProductVersion", _ver),
            StringStruct("LegalCopyright", "Igreja Batista Itacuruçá"),
        ])]),
        VarFileInfo([VarStruct("Translation", [0x0416, 1200])]),
    ],
)

a = Analysis(
    [os.path.join(ROOT, "app.py")],
    pathex=[ROOT],
    datas=[
        (os.path.join(ROOT, "web"), "web"),
        (os.path.join(ROOT, "presets_canais.json"), "."),
        (os.path.join(ROOT, "config.exemplo.json"), "."),
        (os.path.join(ROOT, "modelos"), "modelos"),
    ],
    hiddenimports=["automix", "multicanal", "gravacao", "voz", "reproducao", "versao", "atualizacao",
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
    version=VERSION_INFO,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="X32Facil", upx=False)
