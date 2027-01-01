# pyinstaller OpenNesting.spec --noconfirm   ->   dist/OpenNesting/OpenNesting.exe, dist/OpenNesting-<version>-win64.zip and
# dist/OpenNesting-<version>-setup.exe  (needs requirements-desktop.txt, and Inno Setup 6 for the last one)
import os
import re
import shutil
import subprocess
from pathlib import Path

a = Analysis(["desktop.py"], datas=[("static", "static")], excludes=["tkinter"])
a.binaries = [b for b in a.binaries if "videoio_ffmpeg" not in b[0]]  # 40 MB of video codecs OpenCV never loads here
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="OpenNesting", console=False, icon="static/icon.ico")
COLLECT(exe, a.binaries, a.datas, name="OpenNesting")
# files unpacked from a downloaded zip are marked as from the internet, and .NET refuses to load such DLLs without this
Path("dist/OpenNesting/OpenNesting.exe.config").write_text('<configuration><runtime><loadFromRemoteSources enabled="true"/></runtime></configuration>')
shutil.copy("LICENSE", "dist/OpenNesting/LICENSE.txt")
version = re.search(r'^VERSION = "(.+?)"', open("desktop.py", encoding="utf-8").read(), re.M)[1]
shutil.make_archive(f"dist/OpenNesting-{version}-win64", "zip", "dist", "OpenNesting")
iscc = [f for d in (os.environ["LOCALAPPDATA"] + "/Programs", os.environ["ProgramFiles(x86)"]) for f in Path(d).glob("Inno Setup 6/ISCC.exe")]
if iscc:
    subprocess.run([iscc[0], "/Qp", f"/DVersion={version}", "installer/OpenNesting.iss"], check=True)
else:
    print("Inno Setup 6 is not installed: no installer was made")
