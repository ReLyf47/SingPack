#!/usr/bin/env bash
# Build on x86-64 Linux with Blood 0.0.26, Clang 19+, LLD and the UI development
# libraries below. BLOOD_PKG_OFFICIAL_REPO can point to a clone with the release tag.
set -euo pipefail
cd "$(dirname "$(realpath "$0")")/.."
root=$PWD
stage=$root/build/tools/linux
export BLOOD_TOOLCHAIN=local
if [[ $(blood --version) != "blood 0.0.26 "* ]]; then
    echo "Put the Blood 0.0.26 Linux SDK on PATH." >&2
    exit 1
fi
sdk=$(dirname "$(realpath "$(command -v blood)")")
export BLOOD_STD_STORE=${BLOOD_STD_STORE:-$sdk/std-store} BLOOD_CPU=generic
pkg-config --print-errors --exists wayland-client wayland-protocols xkbcommon xcb xcb-randr freetype2 harfbuzz fontconfig

mkdir -p build/gpu
cd build/gpu
fetch() {
    local file=${1##*/}
    if [[ ! -f $file ]]; then
        curl -fsSL --proto '=https' --retry 3 --retry-all-errors "$1" -o "$file.part"
        mv "$file.part" "$file"
    fi
    echo "$2  $file" | sha256sum -c -
}
zip=wgpu-linux-x86_64-release.zip
fetch "https://github.com/gfx-rs/wgpu-native/releases/download/v29.0.1.1/$zip" \
    95a4d90c071005a98d03eab348beaa6b07e16eb00d1dcdb9f8348f75eb97ec5a
licenses=https://raw.githubusercontent.com/gfx-rs/wgpu-native/v29.0.1.1
fetch "$licenses/LICENSE.MIT" c7fea58d1cfe49634cd92e54fc10a9d871f4b275321a4cd8c09e449122caaeb4
fetch "$licenses/LICENSE.APACHE" a6cba85bc92e0cff7a450b1d873c0eaa2e9fc96bf472df0247a26bec77bf3ff9
unzip -oq "$zip" 'include/webgpu/*.h' lib/libwgpu_native.so

protocols=$(pkg-config --variable=pkgdatadir wayland-protocols)
wayland-scanner client-header "$protocols/stable/xdg-shell/xdg-shell.xml" include/xdg-shell.h
wayland-scanner client-header "$protocols/unstable/xdg-decoration/xdg-decoration-unstable-v1.xml" include/xdg-decoration.h

# Blood accepts native SDK headers under <compiler prefix>/include.
mkdir -p bin
export BLOOD_CC=$PWD/bin/wgpu-clang
cat > "$BLOOD_CC" <<'EOF'
#!/bin/sh
set -eu
if [ "${1-}" = -v ]; then exec clang "$@"; fi
prefix=$(dirname "$(dirname "$(realpath "$0")")")
exec clang -DUI_LINUX_HAS_WGPU=1 -isystem "$prefix/include" -L"$prefix/lib" '-Wl,-rpath,$ORIGIN:$ORIGIN/lib' \
    -Wl,--wrap=wl_proxy_add_listener,--wrap=wl_display_disconnect "$@"
EOF
chmod +x "$BLOOD_CC"
(cd "$root/studio" && blood build --opt 1 singpack.main -o "$root/build/gpu/singpack-ui")

# Without the renderer Blood can still produce a headless executable.
deps=$(ldd singpack-ui)
if [[ $deps != *libwgpu_native.so* || $deps == *"not found"* ]]; then
    echo "Missing native UI libraries in SingPack:" >&2
    echo "$deps" >&2
    exit 1
fi
install -Dm 644 -t "$stage/licenses/blood" "$sdk"/{LICENSE,THIRD-PARTY-NOTICES.md,UNICODE-LICENSE.txt}
install -Dm 644 -t "$stage/licenses/wgpu-native" LICENSE.MIT LICENSE.APACHE
install -m 755 singpack-ui lib/libwgpu_native.so "$stage/"
