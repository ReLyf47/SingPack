#!/bin/bash
# Stage the standalone PkgTool command for both desktop builds on x64 Linux.
# Build dependencies: .NET 10 SDK, curl, unzip and GNU coreutils.
set -euo pipefail
script=$(realpath "$0")
cd "$(dirname "$script")/.."
mkdir -p build/pkgtool-src build/tools/{linux,windows}
cd build/pkgtool-src

fetch() {
    if [ ! -e "$1" ]; then
        curl --fail --location --retry 3 --retry-all-errors --proto '=https' "$2" -o "$1.part"
        mv "$1.part" "$1"
    fi
    echo "$3  $1" | sha256sum --check
}
fetch v0.2 https://codeload.github.com/maxton/LibOrbisPkg/zip/refs/tags/v0.2 \
    ab1be658d3d398a9176dbfc18e8b3b8a50be0c6869bc15e6417459be49e9ade2
fetch PkgTool-0.2.231.zip https://github.com/maxton/LibOrbisPkg/releases/download/v0.2/PkgTool-0.2.231.zip \
    c639e591e35c2431f68410d1771541d95f7308863638f9e3a6eedf1818530097
fetch gpl-3.0.txt https://www.gnu.org/licenses/gpl-3.0.txt \
    3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986

tmp=$(mktemp -d "$PWD/stage.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
unzip -q PkgTool-0.2.231.zip -d "$tmp/windows"
unzip -q v0.2 -d "$tmp"
src=$tmp/LibOrbisPkg-0.2
# Upstream's 2020 Linux runtime aborts on current OpenSSL and ICU releases.
sed -i 's/netcoreapp3.0/net10.0/g' "$src"/{PkgTool.Core,LibOrbisPkg.Core}/*.csproj
dotnet publish "$src/PkgTool.Core" -c Release -r linux-x64 --self-contained \
    -p:PublishTrimmed=true -p:TrimMode=partial -p:InvariantGlobalization=true \
    -p:DebugType=None -o "$tmp/linux"
runtime=$(sed -n 's/.*"version": "\(10\.0\.[0-9]*\)".*/\1/p' "$tmp/linux/PkgTool.Core.runtimeconfig.json")
nuget="$(dotnet nuget locals global-packages --list | cut -d ' ' -f2-)"
notices=$nuget/microsoft.netcore.app.runtime.linux-x64/$runtime
cp "$notices/LICENSE.TXT" "$tmp/linux/DOTNET-LICENSE.txt"
cp "$notices/THIRD-PARTY-NOTICES.TXT" "$tmp/linux/"
cp "$src/LICENSE.txt" "$tmp/linux/"

"$tmp/linux/PkgTool.Core" > "$tmp/verbs"
for verb in pkg_build pkg_validate sfo_new sfo_setentry; do
    grep -q "  $verb " "$tmp/verbs"
done
test -s "$tmp/windows/PkgTool.exe"
test -s "$tmp/windows/LibOrbisPkg.dll"
for system in linux windows; do
    cp v0.2 "$tmp/$system/LibOrbisPkg-v0.2-source.zip"
    cp gpl-3.0.txt "$tmp/$system/"
    cp "$script" "$tmp/$system/rebuild.sh"
    cat > "$tmp/$system/NOTICE.txt" <<'NOTICE'
LibOrbisPkg / PkgTool v0.2, copyright 2018-2020 Maxton, GNU LGPL v3.
Upstream release: https://github.com/maxton/LibOrbisPkg/releases/tag/v0.2
Source is included in LibOrbisPkg-v0.2-source.zip. See LICENSE.txt and gpl-3.0.txt.
Windows includes the original PkgTool-0.2.231.zip binaries. On Linux SingPack
retargets the two .Core projects to .NET 10 without changing their C# code.
See rebuild.sh for the exact procedure and the included .NET license notices.
SingPack calls this separate program from the command line.
NOTICE
    rm -rf "../tools/$system/pkgtool"
    mv "$tmp/$system" "../tools/$system/pkgtool"
done
