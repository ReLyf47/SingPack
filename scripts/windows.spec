"""Run via scripts/windows.py on a Linux host with Wine."""
from pathlib import Path
import sysconfig
from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH).parent
icon = str(root / "build/windows/SingPack.ico")
site = Path(sysconfig.get_path("purelib"))
datas, binaries, hidden = collect_all("sherpa_onnx")
for item in ("LEGAL.md", "LICENSE", "docs/USAGE.md", "docs/PACKAGING.md", "docs/TOOLING.md", "docs/DESKTOP.md"):
    if (root / item).is_file():
        datas.append((str(root / item), str(Path(item).parent)))

tools = root / "build/tools/windows"
datas.extend([
    (str(Path(sysconfig.get_path("stdlib")).parent / "LICENSE.txt"), "licenses/python"),
    (str(next(site.glob("yt_dlp-*.dist-info/licenses/LICENSE"))), "licenses/yt-dlp"),
    (str(next(site.glob("pyinstaller-*.dist-info/licenses/COPYING.txt"))), "licenses/pyinstaller")
])

a = Analysis([str(root / "studio.py")], datas=datas, binaries=binaries, hiddenimports=hidden,
             hookspath=[SPECPATH])
pyz = PYZ(a.pure)
# Keep the external programs together with their notices and models.
extras = [("tools/" + path.relative_to(tools).as_posix(), str(path), "DATA")
          for path in sorted(tools.rglob("*")) if path.is_file()
          and path.name not in {"radvideo64.exe", "RAD-NOTICE.txt"}]
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="SingPack", icon=icon, upx=False, console=False)
COLLECT(exe, a.binaries, a.datas, extras, name="SingPack", upx=False)
EXE(pyz, a.scripts, a.binaries, a.datas, extras, name="SingPack-Windows-x64", icon=icon, upx=False, console=False)
