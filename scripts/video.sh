#!/usr/bin/env bash
# Stage RAD Video Tools for a private desktop build on x86-64 Linux.
set -euo pipefail
cd "$(dirname "$0")/.."
target=${1:?Specify linux or windows}
case "$target" in linux|windows) ;; *) exit 2 ;; esac
stage=build/tools/$target
mkdir -p build/rad "$stage"
installer=build/rad/RADTools.exe
if [[ ! -f "$installer" ]]; then
    curl -fsSL --proto '=https' --retry 3 https://www.radgametools.com/down/Bink/RADTools.exe -o "$installer.part"
    mv "$installer.part" "$installer"
fi
echo "30631e5cbd0e1bb4fb1193bd830de397bba3e2e9f1ca21ec963ae46f5013b6aa  $installer" | sha256sum -c -
7z e -y -obuild/rad "$installer" radvideo64.exe
echo "4ff8d776859e0a48d7f0978a96cfabf4e8171d049b7fbe986dc0d8b785efb628  build/rad/radvideo64.exe" | sha256sum -c -
install -m755 build/rad/radvideo64.exe "$stage/"
cat > "$stage/RAD-NOTICE.txt" <<'NOTICE'
RAD Video Tools 2026.12, copyright 1994–2026 Epic Games, Inc.
Private build. Do not redistribute this encoder or bundles containing it.
https://www.radgametools.com/bnkdown.htm
https://www.radgametools.com/binkfaq.htm
NOTICE

if [[ "$target" == linux ]]; then
    # Wine's loader locates its 64-bit libraries and data relative to bin/.
    wine="$stage/wine"
    mkdir -p "$wine"/{bin,lib/wine/x86_64-unix,share/wine}
    cp -L /usr/bin/{wine,winepath,wineserver} "$wine/bin/"
    cp /usr/lib/wine/x86_64-unix/{*.so,wine,wine-preloader} "$wine/lib/wine/x86_64-unix/"
    cp -rL /usr/lib/wine/x86_64-windows "$wine/lib/wine/"
    cp -rL /usr/share/wine/{fonts,nls,winmd,wine.inf} "$wine/share/wine/"
    cp /usr/share/licenses/spdx/LGPL-2.1-or-later.txt "$wine/LICENSE"
    printf '%s\n' "$(/usr/bin/wine --version)" 'Wine project contributors, https://www.winehq.org/' > "$wine/NOTICE"
fi
