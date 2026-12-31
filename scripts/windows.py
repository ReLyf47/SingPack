"""Build Windows x64 on Linux with pip, Wine, ImageMagick and msitools (wixl)."""

import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "build/windows"
APP = Path("release/SingPack")
OUTPUT = ROOT / "dist/SingPack-Windows-x64"
PYTHON_URL = "https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg"
PYTHON_SHA256 = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"


def freeze():
    runtime = Path("python.nupkg")
    if not runtime.exists():
        part = runtime.with_suffix(".part")
        urllib.request.urlretrieve(PYTHON_URL, part)
        part.replace(runtime)
    if hashlib.sha256(runtime.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise ValueError(f"Invalid Python archive. Remove {runtime.resolve()} and retry.")
    if not Path("tools/python.exe").exists():
        with zipfile.ZipFile(runtime) as archive:
            archive.extractall(members=[m for m in archive.namelist() if m.startswith("tools/")])
    site = Path("tools/Lib/site-packages")
    required_pkgs = (
        "pyinstaller==6.22.3", "pefile==2023.2.7", "pywin32-ctypes==0.2.3",
        "numpy==2.2.6", "sherpa-onnx==2.0.4", "sen-romanizer==0.1.0",
        "uroman==1.3.1.1", "regex==2025.11.3", "yt-dlp==2026.12.12",
    )
    installed = {p.name.lower() for p in site.glob("*.dist-info")} if site.is_dir() else set()
    needed = {f"{pkg.split('==')[0].replace('-', '_')}-{pkg.split('==')[1]}.dist-info".lower()
              for pkg in required_pkgs}
    if not needed.issubset(installed):
        wheels = Path("wheels")
        offline = (["--no-index", "--find-links", str(wheels)]
                   if wheels.is_dir() and any(wheels.glob("*.whl")) else [])
        subprocess.run([
            sys.executable, "-m", "pip", "install", "--target", str(site), "--upgrade",
            "--platform", "win_amd64", "--python-version", "3.12", "--only-binary=:all:",
            "--no-compile", *offline, *required_pkgs
        ], check=True)
    subprocess.run(["magick", "-background", "none", "-density", "512", "../../studio/logo.svg",
                    "-define", "icon:auto-resize=256,128,64,48,32,16", "SingPack.ico"], check=True)
    os.environ.update(WINEPREFIX=str(WORK / "wine"), WINEDEBUG="-all", OPENBLAS_NUM_THREADS="1",
                      WINEDLLOVERRIDES="mscoree,mshtml,winemenubuilder.exe=")
    subprocess.run(["wine", "tools/python.exe", "-m", "PyInstaller", "--noconfirm",
                    "--distpath", "release", "../../scripts/windows.spec"], check=True)


def installer():
    wix = ET.fromstring("""
    <Wix xmlns="http://schemas.microsoft.com/wix/2006/wi">
      <Product Id="*" Name="SingPack" Manufacturer="SingPack" Version="1.4.0" Language="1033"
               UpgradeCode="C48CBACB-B7A1-4370-A726-5F270456B022">
        <Package InstallerVersion="500" Compressed="yes" InstallScope="perUser"/>
        <Media Id="1" Cabinet="SingPack.cab" EmbedCab="yes"/>
        <Icon Id="SingPack.ico" SourceFile="SingPack.ico"/>
        <Property Id="ARPPRODUCTICON" Value="SingPack.ico"/>
        <Directory Id="TARGETDIR" Name="SourceDir">
          <Directory Id="DesktopFolder"/>
          <Directory Id="ProgramMenuFolder"/>
          <Directory Id="LocalAppDataFolder">
            <Directory Id="INSTALLDIR" Name="SingPack"/>
          </Directory>
        </Directory>
        <Feature Id="Main" Title="SingPack" Level="1"/>
      </Product>
    </Wix>""")
    if version := os.environ.get("SINGPACK_VERSION"):
        wix.find("{*}Product").set("Version", version)
    ET.register_namespace("", "http://schemas.microsoft.com/wix/2006/wi")
    feature = wix.find(".//{*}Feature")
    folders = {APP: wix.find(".//*[@Id='INSTALLDIR']")}
    for i, path in enumerate(sorted(APP.rglob("*"))):
        folder = folders[path.parent]
        if path.is_dir():
            folders[path] = ET.SubElement(folder, "Directory", Id=f"D{i}", Name=path.name)
            continue
        component = ET.SubElement(folder, "Component", Id=f"C{i}", Guid="*", Win64="yes")
        file = ET.SubElement(component, "File", Id=f"F{i}", Source=str(path), KeyPath="yes")
        ET.SubElement(feature, "ComponentRef", Id=f"C{i}")
        if path == APP / "SingPack.exe":
            for target in ("DesktopFolder", "ProgramMenuFolder"):
                ET.SubElement(file, "Shortcut", Id=f"Launch{target}", Directory=target,
                              Name="SingPack", WorkingDirectory="INSTALLDIR", Icon="SingPack.ico")
    ET.ElementTree(wix).write("SingPack.wxs", encoding="utf-8")
    subprocess.run(["wixl", "-a", "x64", "-o", str(OUTPUT.with_suffix(".msi")), "SingPack.wxs"],
                   check=True)


def package():
    for required in ("tools/singpack-ui.exe", "numpy-2.2.6.dist-info/LICENSE.txt", "tools/pkgtool/PkgTool.exe",
                     "tools/ffmpeg.exe", "tools/ffprobe.exe", "tools/xmp-decode.exe", "tools/models/vocals.fp16.onnx",
                     "tools/models/accompaniment.fp16.onnx", "tools/models/tiny-encoder.int8.onnx",
                     "tools/models/tiny-decoder.int8.onnx", "tools/models/tiny-tokens.txt"):
        path = APP / "_internal" / required
        if not path.is_file():
            raise FileNotFoundError(path)
    shutil.copy(APP.parent / (OUTPUT.name + ".exe"), OUTPUT.with_suffix(".exe"))
    installer()
    files = subprocess.check_output(["msiextract", "-l", OUTPUT.with_suffix(".msi")], text=True)
    if set(files.splitlines()) != {str(f.relative_to(APP.parent)) for f in APP.rglob("*") if f.is_file()}:
        raise RuntimeError("Installer and staged file lists differ.")


if __name__ == "__main__":
    WORK.mkdir(parents=True, exist_ok=True)
    OUTPUT.parent.mkdir(exist_ok=True)
    os.chdir(WORK)
    freeze()
    package()
