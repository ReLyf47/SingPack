#!/usr/bin/env bash
# Cross-compile the Blood native desktop UI on Linux using Clang, LLD and MinGW-w64.
set -euo pipefail
cd "$(dirname "$(realpath "$0")")/.."
root=$PWD
stage=$root/build/tools/windows
export PATH="$root/build/blood-sdk:$root/build/ffmpeg/compiler/usr/bin:$PATH"
export BLOOD_TOOLCHAIN=local BLOOD_CC=clang BLOOD_CPU=generic
sdk=$(dirname "$(realpath "$(command -v blood)")")
export BLOOD_STD_STORE=${BLOOD_STD_STORE:-$sdk/std-store}
if [[ $(blood --version) != "blood 0.0.26 "* ]]; then
    echo "Put the Blood 0.0.26 Linux SDK on PATH." >&2
    exit 1
fi

# Use Blood's Windows runtime and Win32 host with MinGW's C runtime and import libraries.
target=x86_64-w64-mingw32
kernel=$(realpath "$("$target-gcc" -print-file-name=libkernel32.a)")
gccdir=$(dirname "$("$target-gcc" -print-libgcc-file-name)")
cc=(clang --target="$target" --sysroot="${kernel%/lib/libkernel32.a}")
mkdir -p "$stage"
work=$(mktemp -d "$root/build/ui-windows.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
(cd studio && blood build singpack.main --target windows-x64 --emit-ir -o "$work")
cd "$work"
# Clang 23.1.5 can miscompile Blood's generated loops at -O2 and -O3.
printf '%s\0' *.ll native/*/*/*.c | xargs -0 -P "${JOBS:-3}" -n 2 "${cc[@]}" \
    -c -O1 -ffp-contract=off -Wno-override-module -std=c23 \
    -DWIN32_LEAN_AND_MEAN -DNOMINMAX -DUNICODE -D_UNICODE -DCOBJMACROS
"${cc[@]}" -L"$gccdir" -fuse-ld=lld -static -Wl,--stack,8388608 -mwindows \
    -o singpack-ui.exe *.o blood0.res -lsynchronization -lbcrypt -lws2_32 -lucrt \
    -ld3d12 -ldxgi -ldwrite -ldwmapi -ldcomp -limm32 -lole32 -loleaut32 -ldxguid -luser32 -lgdi32
install -Dm 644 -t "$stage/licenses/blood" "$sdk"/{LICENSE,THIRD-PARTY-NOTICES.md,UNICODE-LICENSE.txt}
install -m 755 singpack-ui.exe "$stage/"
