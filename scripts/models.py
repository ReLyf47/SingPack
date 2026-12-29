"""Stage the offline models and their notices. Requires curl and Python 3.12."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tarfile

build = Path(__file__).resolve().parents[1] / "build"
cache = build / "models"
cache.mkdir(exist_ok=True, parents=True)
outputs = [build / "tools" / target / "models" for target in ("windows", "linux")]
for dest in outputs:
    dest.mkdir(exist_ok=True, parents=True)


def fetch(name, url, digest):
    path = cache / name
    if not path.exists():
        subprocess.run(["curl", "-fL", "--retry", "4", "--retry-all-errors",
                        "--proto", "=https", url, "-o", str(path)+".part"], check=True)
        Path(str(path)+".part").rename(path)
    with path.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != digest:
            raise ValueError(f"Unexpected checksum for {name}. Review the upstream file.")
    return path


archives = [
    ("source-separation-models/sherpa-onnx-spleeter-2stems-fp16.tar.bz2",
     "d54561979bd2e08a51e7dbd99ac36bb47564e089eefd403636dbca93e811bba2",
     ["vocals.fp16.onnx", "accompaniment.fp16.onnx"]),
    ("asr-models/sherpa-onnx-whisper-tiny.tar.bz2",
     "c46116994e539aa165266d96b325252728429c12535eb9d8b6a2b10f129e66b1",
     ["tiny-tokens.txt", "tiny-encoder.int8.onnx", "tiny-decoder.int8.onnx"]),
]
for release, digest, names in archives:
    url = "https://github.com/k2-fsa/sherpa-onnx/releases/download/" + release
    archive = fetch(Path(release).name, url, digest)
    with tarfile.open(archive, "r|bz2") as tar:
        found = set()
        for member in tar:
            name = Path(member.name).name
            if member.isfile() and name in names:
                with tar.extractfile(member) as src, (outputs[0] / name).open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                shutil.copyfile(outputs[0] / name, outputs[1] / name)
                found.add(name)
        if found != set(names):
            raise ValueError(f"Missing files in {archive}")

notices = {
    "openai/whisper/main/LICENSE": "b5d65a59060e68c4ff940e1eddfa6f94b2d68fdf58ed7f4dd57721c997e35e9d",
    "deezer/spleeter/master/LICENSE": "b15e40c921ec6fe997e0d88ddab9c26fb915bebbbb9496530d3f98f317d4325a",
    "k2-fsa/sherpa-onnx/master/LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    "microsoft/onnxruntime/main/LICENSE": "2f07c72751aed99790b8a4869cf2311df85a860b22ded05fa22803587a48922c",
    "microsoft/onnxruntime/main/ThirdPartyNotices.txt": "d8696258afcf9df7827a5e01d6b6d55ee9b461b4e82020f5f48242deb9cc2270",
}
for source, digest in notices.items():
    name = source.split("/")[1] + "-" + Path(source).name
    notice = fetch(name, "https://raw.githubusercontent.com/" + source, digest)
    for dest in outputs:
        shutil.copyfile(notice, dest / name)
