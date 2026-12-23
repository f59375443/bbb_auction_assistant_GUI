# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all
from pathlib import Path

root = Path(SPECPATH)
datas,binaries,hidden = collect_all('rapidocr_onnxruntime')
app = Analysis([str(root/'autoplayer'/'exe_entry.py')],pathex=[str(root)],
               datas=datas,binaries=binaries,hiddenimports=hidden,noarchive=False)
dash = Analysis([str(root/'dashboard_entry.py')],pathex=[str(root)],noarchive=False)

def binary(analysis, name):
    return EXE(PYZ(analysis.pure),analysis.scripts,[],exclude_binaries=True,
               name=name,debug=False,strip=False,upx=False,console=True)

assistant = binary(app,'竞拍自动助手')
dashboard = binary(dash,'竞拍状态看板')
package = COLLECT(assistant,dashboard,app.binaries,app.datas,dash.binaries,dash.datas,
                  strip=False,upx=False,name='Windows可运行版')
