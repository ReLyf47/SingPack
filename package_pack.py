"""Build and validate a checked local pack with the LibOrbisPkg CLI."""

import re
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from letssing import BuildError


def invoke(tool, *args):
    proc = subprocess.run([tool, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    log = proc.stdout.strip()
    if proc.returncode or re.search(r"(?im)^\s*(error:|exception:|\[error\])", log):
        raise BuildError(log[-2000:] or f"PkgTool failed during {args[0]}")
    return log


def ensure_sfo(tool, pack):
    target = pack / "sce_sys" / "param.sfo"
    if target.is_file():
        return
    try:
        fields = {p.get("key"): p.text for p in ET.parse(pack / "param.sfx").getroot()}
    except ET.ParseError as exc:
        raise BuildError(f"Cannot read param.sfx: {exc}") from exc
    sizes = dict(ATTRIBUTE=4, CATEGORY=4, CONTENT_ID=48, FORMAT=4, TITLE=128, TITLE_ID=12, VERSION=8)
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        sfo = Path(tmp) / "param.sfo"
        invoke(tool, "sfo_new", sfo)
        for key, size in sizes.items():
            kind = "integer" if key == "ATTRIBUTE" else "utf8"
            value = fields.get(key)
            if not value or (kind == "utf8" and len(value.encode()) >= size):
                raise BuildError(f"Missing or invalid {key} in param.sfx")
            invoke(tool, "sfo_setentry", "--type", kind, "--maxsize", str(size),
                   "--value", value, sfo, key)
        sfo.rename(target)


def _run_watched_pkg(tool, args, output_dir, expected_bytes, progress):
    chunks = []
    done = threading.Event()
    with subprocess.Popen([tool, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding="utf-8", errors="replace") as proc:
        def reader():
            for line in proc.stdout:
                chunks.append(line)
                if progress:
                    m = re.search(r"(\d{1,3})%", line)
                    if m:
                        pct = min(99, int(m.group(1)))
                        progress(0.10 + 0.75 * (pct / 100.0), "Building PS4 package", f"{pct}% complete")

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        while proc.poll() is None:
            if progress and expected_bytes > 0:
                cur_bytes = sum(p.stat().st_size for p in output_dir.glob("*.pkg") if p.is_file())
                frac = 0.10 + 0.74 * min(0.99, cur_bytes / max(1, expected_bytes))
                progress(frac, "Building PS4 package",
                         f"{cur_bytes / 1e6:.1f} / {expected_bytes / 1e6:.1f} MB")
            time.sleep(0.15)
        code = proc.wait()
        t.join()
    done.set()
    log = "".join(chunks).strip()
    if code or re.search(r"(?im)^\s*(error:|exception:|\[error\])", log):
        raise BuildError(log[-2000:] or f"PkgTool failed during {args[0]}")
    return log


def build(tool, pack, refresh, progress=None):
    if not tool:
        raise BuildError("PkgTool is missing. Use the bundled desktop build or install LibOrbisPkg.")
    if progress:
        progress(0.04, "Preparing package metadata", "Checking param.sfo & Project.gp4")
    ensure_sfo(tool, pack)
    refresh("gp4", pack)
    project = pack / "Project.gp4"
    try:
        package = ET.parse(project).find("./volume/package")
    except ET.ParseError as exc:
        raise BuildError(f"Invalid project XML. Check the pack's filenames. {exc}") from exc
    if package is None or not re.fullmatch(r"[\w-]+", package.get("content_id", "")):
        raise BuildError("Invalid content ID in Project.gp4.")
    expected_bytes = sum(f.stat().st_size for f in pack.rglob("*")
                         if f.is_file() and "_stage" not in f.parts and f.name != "Project.gp4")
    if progress:
        progress(0.10, "Building PS4 package", f"~{expected_bytes / 1e6:.1f} MB pack")
    # Never overwrite a previous build and never include the result in the pack.
    output = Path(tempfile.mkdtemp(prefix=f"{pack.name}-build-", dir=pack.parent))
    log = _run_watched_pkg(tool, ["pkg_build", project, output], output, expected_bytes, progress)
    packages = list(output.glob("*.pkg"))
    if len(packages) != 1:
        raise BuildError(f"Expected one package in {output}.\n{log[-1000:]}")
    if progress:
        progress(0.86, "Validating package", packages[0].name)
    report = invoke(tool, "pkg_validate", packages[0])
    lines = [line.strip() for line in report.splitlines() if line.strip()]
    # Clean packs have 24 checks. Retail metadata such as icon0.png adds checks.
    if len(lines) < 24 or not all(line.startswith("[OK]") for line in lines):
        raise BuildError(f"Validation failed. Do not install {packages[0]}.\n{report[-1500:]}")
    if progress:
        progress(1.0, "Package ready", f"{len(lines)} checks passed · {packages[0].stat().st_size / 1e6:.1f} MB")
    return {"path": str(packages[0]), "checks": len(lines), "size": packages[0].stat().st_size}
