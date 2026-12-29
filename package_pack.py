"""Build and validate a checked local pack with the LibOrbisPkg CLI."""

import re
import subprocess
import tempfile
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


def build(tool, pack, refresh):
    if not tool:
        raise BuildError("PkgTool is missing. Use the bundled desktop build or install LibOrbisPkg.")
    ensure_sfo(tool, pack)
    refresh("gp4", pack)
    project = pack / "Project.gp4"
    try:
        package = ET.parse(project).find("./volume/package")
    except ET.ParseError as exc:
        raise BuildError(f"Invalid project XML. Check the pack's filenames. {exc}") from exc
    if package is None or not re.fullmatch(r"[\w-]+", package.get("content_id", "")):
        raise BuildError("Invalid content ID in Project.gp4.")
    # Never overwrite a previous build and never include the result in the pack.
    output = Path(tempfile.mkdtemp(prefix=f"{pack.name}-build-", dir=pack.parent))
    log = invoke(tool, "pkg_build", project, output)
    packages = list(output.glob("*.pkg"))
    if len(packages) != 1:
        raise BuildError(f"Expected one package in {output}.\n{log[-1000:]}")
    report = invoke(tool, "pkg_validate", packages[0])
    lines = [line.strip() for line in report.splitlines() if line.strip()]
    # Clean packs have 24 checks. Retail metadata such as icon0.png adds checks.
    if len(lines) < 24 or not all(line.startswith("[OK]") for line in lines):
        raise BuildError(f"Validation failed. Do not install {packages[0]}.\n{report[-1500:]}")
    return {"path": str(packages[0]), "checks": len(lines), "size": packages[0].stat().st_size}
