"""Build with python -m PyInstaller --noconfirm scripts/linux.spec."""
from pathlib import Path
import sysconfig
from PyInstaller.utils.hooks import collect_dynamic_libs

root = Path(SPECPATH).parent
tools = root / "build/tools/linux"
site = Path(sysconfig.get_path("purelib"))
assets = [(str(root / "LICENSE"), "."), (str(root / "LEGAL.md"), ".")]
for doc in ("TOOLING", "USAGE", "PACKAGING", "DESKTOP"):
    assets.append((str(root / "docs" / (doc + ".md")), "docs"))
for name, path in (("python", Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"),
                   ("numpy", next(site.glob("numpy-*.dist-info/LICENSE.txt"))),
                   ("pyinstaller", next(site.glob("pyinstaller-*.dist-info/licenses/COPYING.txt")))):
    assets.append((str(path), "licenses/" + name))

analysis = Analysis([str(root / "studio.py")], datas=assets, binaries=collect_dynamic_libs("sherpa_onnx"))
executables = {"singpack-ui", "ffmpeg", "ffprobe", "pkgtool/PkgTool.Core"}
if (tools / "radvideo64.exe").is_file():
    executables.update({"wine/bin/wine", "wine/bin/winepath", "wine/bin/wineserver",
                        "wine/lib/wine/x86_64-unix/wine", "wine/lib/wine/x86_64-unix/wine-preloader"})
for name in executables | {"libwgpu_native.so", "models/tiny-tokens.txt", "models/tiny-encoder.int8.onnx",
                            "models/tiny-decoder.int8.onnx", "models/vocals.fp16.onnx",
                            "models/accompaniment.fp16.onnx"}:
    if not (tools / name).is_file():
        raise FileNotFoundError(tools / name)
# Keep the independent .NET runtime next to PkgTool, separate from Python libraries.
extras = []
for file in sorted(tools.rglob("*")):
    if file.is_file():
        name = file.relative_to(tools).as_posix()
        extras.append(("tools/" + name, str(file), "BINARY" if name in executables else "DATA"))
exe = EXE(PYZ(analysis.pure), analysis.scripts, analysis.binaries, analysis.datas, extras,
          name="SingPack-Linux-x64", console=True, upx=False)
