#!/usr/bin/env bash
# On x86-64 Linux, install CMake, Meson, Ninja, make, NASM, pkg-config, musl-gcc and
# x86_64-w64-mingw32-gcc. Set RUNTIME_LICENSE if the musl/MinGW notices aren't
# under /usr/share/licenses. Run scripts/ffmpeg.sh linux or scripts/ffmpeg.sh windows.
set -euo pipefail
script=$(realpath "$0")
root=$(dirname "$(dirname "$script")")
target=${1:?Specify linux or windows}
stage="$root/build/tools/$target"
# Prevent sub-projects' git-based version scripts from reading SingPack's .git.
export GIT_CEILING_DIRECTORIES="$root"
case "$target" in
    linux)   cc=musl-gcc; ar=ar; ranlib=ranlib; strip=strip; ext=; system=Linux; cross=()
             runtime=musl/COPYRIGHT ;;
    windows) cc=x86_64-w64-mingw32-gcc; ar=x86_64-w64-mingw32-ar; ranlib=x86_64-w64-mingw32-ranlib
             strip=x86_64-w64-mingw32-strip; ext=.exe; system=Windows
             cross=(--enable-cross-compile --target-os=mingw32 --arch=x86_64 --cross-prefix=x86_64-w64-mingw32-)
             runtime=mingw-w64-crt/COPYING.MinGW-w64-runtime.txt ;;
    *) exit 2 ;;
esac
license=$(realpath "${RUNTIME_LICENSE:-/usr/share/licenses/$runtime}")
test -s "$license"
mkdir -p "$root/build/ffmpeg/$target/src" "$stage/ffmpeg-source"
cd "$root/build/ffmpeg/$target"
jobs=${JOBS:-$(nproc 2>/dev/null || echo 3)}

fetch() {
    file=${3:-${1##*/}}
    if [[ ! -f "src/$file" ]]; then
        if [[ -f "$root/build/ffmpeg/linux/src/$file" ]]; then
            cp "$root/build/ffmpeg/linux/src/$file" "src/$file"
        else
            curl -fsSL --proto '=https' --retry 5 --retry-all-errors "$1" -o "src/$file.part"
            mv "src/$file.part" "src/$file"
        fi
    fi
    echo "$2  src/$file" | sha256sum -c -
    if [[ $file == mobipeg-*.tar.gz ]]; then rm -rf "mobipeg-$revision"; fi
    if [[ $file != *.txt ]]; then tar -xf "src/$file"; fi
    cp "src/$file" "$stage/ffmpeg-source/"
}

revision=6b121ba8ab4ebae3af2c402dcb8ee16b187ec894
fetch "https://codeload.github.com/quatric/mobipeg/tar.gz/$revision" \
    7fdae138c6dba6f061a44c0f44d153f8342fc74a05dab0d028932b8edd41dca8 "mobipeg-$revision.tar.gz"
fetch https://www.gnu.org/licenses/agpl-3.0.txt \
    0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0
fetch https://downloads.xiph.org/releases/ogg/libogg-1.3.6.tar.xz \
    5c8253428e181840cd20d41f3ca16557a9cc04bad4a3d04cce84808677fa1061
fetch https://downloads.xiph.org/releases/vorbis/libvorbis-1.3.7.tar.xz \
    b33cc4934322bcbf6efcbacf49e3ca01aadbea4114ec9589d1b1e9d20f72954b
fetch https://zlib.net/fossils/zlib-1.4.tar.gz \
    02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584
fetch https://sourceware.org/pub/bzip2/bzip2-1.0.8.tar.gz \
    ab5a03176ee106d3f0fa90e381da478ddae405918153cca248e682cd0c4a2269
fetch https://github.com/tukaani-project/xz/releases/download/v5.8.5/xz-5.8.5.tar.xz \
    753b33d20371fc0765e202763ef7771000b255fcb0b73951cf8c2baa86be47d2
fetch https://code.videolan.org/videolan/dav1d/-/archive/1.6.0/dav1d-1.6.0.tar.bz2 \
    5df52713ac44bb3465aa423ff6000974a783ff09d6b0bff4099488ea30bdc061
fetch https://codeload.github.com/google/liblc3/tar.gz/refs/tags/v1.1.3 \
    276752ff54ce6a77d54ec133397b9d7e71f90caf3d9afa32d8b0e891b8ecb8af "liblc3-1.1.3.tar.gz"
fetch https://codeload.github.com/drowe67/codec2/tar.gz/refs/tags/2.0.0 \
    c2e7d9904bb1be4916ca551b61da615fc20c326116749e219962829c16e31c70 "codec2-2.0.0.tar.gz"
fetch https://codeload.github.com/uavs3/uavs3d/tar.gz/refs/tags/1.2 \
    faa1f1f82badc0603d9944bb5af7b961dd42236e2c3a7aa8fcfc080bbeb5b157 "uavs3d-1.2.tar.gz"
fetch https://codeload.github.com/mpeg5/xevd/tar.gz/refs/tags/v0.8.0 \
    258d626fbb6c7ea1677b4fb0ffed3eaca2ec312810d6a76f67359fdc16068472 "xevd-0.8.0.tar.gz"
fetch https://github.com/libxmp/libxmp/releases/download/libxmp-4.7.4/libxmp-4.7.4.tar.gz \
    a25583aa3b031c78ba0b4e83387fa596fb05742622e60f60d1540ee2af79b8d9

local_dir="$PWD/local"
mkdir -p "$local_dir/include" "$local_dir/lib/pkgconfig"
export PKG_CONFIG_LIBDIR="$local_dir/lib/pkgconfig" PKG_CONFIG_PATH=

cmake_common=(
    -G Ninja
    -DCMAKE_SYSTEM_NAME="$system"
    -DCMAKE_SYSTEM_PROCESSOR=x86_64
    -DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY
    -DCMAKE_INSTALL_PREFIX="$local_dir"
    -DCMAKE_INSTALL_LIBDIR=lib
    -DCMAKE_C_COMPILER="$cc"
    -DCMAKE_AR="$(command -v "$ar")"
    -DCMAKE_RANLIB="$(command -v "$ranlib")"
    -DCMAKE_EXE_LINKER_FLAGS=-static
    -DCMAKE_POLICY_VERSION_MINIMUM=3.10
    -DCMAKE_BUILD_TYPE=Release
    -DBUILD_SHARED_LIBS=OFF
    -DBUILD_TESTING=OFF
)

# 1. Core Ogg / Vorbis / zlib
for dep in libogg-1.3.6 libvorbis-1.3.7 zlib-1.4; do
    rm -rf "$dep/build"
    cmake -S "$dep" -B "$dep/build" "${cmake_common[@]}" \
        -DINSTALL_DOCS=OFF -DZLIB_BUILD_SHARED=OFF -DZLIB_BUILD_TESTING=OFF
    cmake --build "$dep/build" --parallel "$jobs" --target install
done
# On MinGW zlib installs libzs.a, while its zlib.pc asks pkg-config for -lz.
if [[ -f "$local_dir/lib/libzs.a" ]]; then ln -sf libzs.a "$local_dir/lib/libz.a"; fi

# 2. bzip2 (pure C, direct static build for musl and MinGW)
(
    cd bzip2-1.0.8
    rm -f *.o libbz2.a
    for src_c in blocksort huffman crctable randtable compress decompress bzlib; do
        "$cc" -O3 -D_FILE_OFFSET_BITS=64 -c "$src_c.c" -o "$src_c.o"
    done
    "$ar" rcs "$local_dir/lib/libbz2.a" blocksort.o huffman.o crctable.o randtable.o compress.o decompress.o bzlib.o
    "$ranlib" "$local_dir/lib/libbz2.a"
    cp bzlib.h "$local_dir/include/"
)

# 3. xz / liblzma (LZMA TIFF & compressed streams)
rm -rf xz-5.8.5/build
cmake -S xz-5.8.5 -B xz-5.8.5/build "${cmake_common[@]}" \
    -DXZ_NLS=OFF -DXZ_TOOL_XZ=OFF -DXZ_TOOL_XZDEC=OFF -DXZ_TOOL_LZMADEC=OFF \
    -DXZ_TOOL_LZMAINFO=OFF -DXZ_TOOL_SCRIPTS=OFF -DXZ_DOC=OFF
cmake --build xz-5.8.5/build --parallel "$jobs" --target install

# 4. Meson cross/native setup for dav1d (AV1 + AVIF) and liblc3 (Bluetooth LE Audio)
meson_args=(--default-library=static --buildtype=release -Db_lto=false --prefix="$local_dir" --libdir=lib -Dc_link_args=-static)
if [[ "$target" == "windows" ]]; then
    cat > meson-cross.ini <<EOF
[binaries]
c = 'x86_64-w64-mingw32-gcc'
ar = 'x86_64-w64-mingw32-ar'
strip = 'x86_64-w64-mingw32-strip'
windres = 'x86_64-w64-mingw32-windres'
pkg-config = 'pkg-config'

[properties]
needs_exe_wrapper = true

[host_machine]
system = 'windows'
cpu_family = 'x86_64'
cpu = 'x86_64'
endian = 'little'
EOF
    meson_args+=(--cross-file "$PWD/meson-cross.ini")
fi

rm -rf dav1d-1.6.0/build
CC="$cc" LDFLAGS=-static meson setup dav1d-1.6.0/build dav1d-1.6.0 "${meson_args[@]}" \
    -Denable_tools=false -Denable_tests=false -Denable_examples=false -Denable_docs=false
ninja -C dav1d-1.6.0/build -j"$jobs" install

rm -rf liblc3-1.1.3/build
CC="$cc" LDFLAGS=-static meson setup liblc3-1.1.3/build liblc3-1.1.3 "${meson_args[@]}" \
    -Dtools=false -Dpython=false
ninja -C liblc3-1.1.3/build -j"$jobs" install

# 5. Codec 2 (low-bitrate speech codec)
rm -rf codec2-2.0.0/build
cmake -S codec2-2.0.0 -B codec2-2.0.0/build "${cmake_common[@]}" \
    -DUNITTEST=OFF -DHF_DATA=OFF
cmake --build codec2-2.0.0/build --parallel "$jobs" --target codec2
mkdir -p "$local_dir/include/codec2"
install -m 644 codec2-2.0.0/build/src/libcodec2.a "$local_dir/lib/"
install -m 644 codec2-2.0.0/src/codec2.h codec2-2.0.0/src/codec2_comp.h \
    codec2-2.0.0/src/codec2_math.h codec2-2.0.0/build/codec2/version.h \
    "$local_dir/include/codec2/"

# 6. uavs3d (AVS3 video decoder)
rm -rf uavs3d-1.2/build
mkdir -p uavs3d-1.2/build
cat > uavs3d-1.2/build/version.h <<'EOF'
#ifndef __VERSION_H__
#define __VERSION_H__
#define VER_MAJOR 1
#define VER_MINOR 2
#define VER_BUILD 0
#define VERSION_TYPE "release"
#define VERSION_STR "1.2.0"
#define VERSION_SHA1 "release-1.2"
#endif
EOF
cmake -S uavs3d-1.2 -B uavs3d-1.2/build "${cmake_common[@]}" -DCOMPILE_10BIT=ON
cmake --build uavs3d-1.2/build --parallel "$jobs" --target uavs3d
cmake --install uavs3d-1.2/build --component Unspecified 2>/dev/null || \
    cmake --build uavs3d-1.2/build --parallel "$jobs" --target install

# 7. xevd (MPEG-5 EVC video decoder, Main + Baseline profiles)
rm -rf xevd-0.8.0/build
printf 'v0.8.0\n' > xevd-0.8.0/version.txt
cmake -S xevd-0.8.0 -B xevd-0.8.0/build "${cmake_common[@]}" \
    -DXEVD_APP_STATIC_BUILD=ON
cmake --build xevd-0.8.0/build --parallel "$jobs" --target xevd
cmake --build xevd-0.8.0/build --parallel "$jobs" --target install
rm -f "$local_dir"/lib/libxevd.so* "$local_dir"/lib/libxevd.dll* "$local_dir"/lib/libxevd.dll.a "$local_dir"/bin/libxevd.dll
if [[ -f "$local_dir/lib/xevd/libxevd.a" ]]; then
    cp -f "$local_dir/lib/xevd/libxevd.a" "$local_dir/lib/libxevd.a"
fi
if [[ -f "$local_dir/lib/pkgconfig/xevd.pc" ]]; then
    sed -i 's|^Cflags:.*|Cflags: -I${includedir} -DXEVD_STATIC_DEFINE|' "$local_dir/lib/pkgconfig/xevd.pc"
fi

# 8. libxmp + static xmp-decode helper (60+ tracker/module music formats)
rm -rf libxmp-4.7.4/build
cmake -S libxmp-4.7.4 -B libxmp-4.7.4/build "${cmake_common[@]}" \
    -DBUILD_STATIC=ON -DBUILD_SHARED=OFF -DWITH_UNIT_TESTS=OFF
cmake --build libxmp-4.7.4/build --parallel "$jobs" --target install
"$cc" -O3 -DLIBXMP_STATIC -I"$local_dir/include" "$root/scripts/xmp_decode.c" \
    "$local_dir/lib/libxmp.a" -lm -static -o "xmp-decode$ext"
"$strip" "xmp-decode$ext"
install -m 755 "xmp-decode$ext" "$stage/"

# 9. Mobipeg FFmpeg + FFprobe with ALL demuxers, decoders, parsers, BSFs + pure-C codec libs
(
    cd "mobipeg-$revision"
    patch -p1 < "$root/scripts/bink2enc-fast.patch"
    ./configure "${cross[@]}" --cc="$cc" \
        --extra-cflags="-O3 -I$local_dir/include -DLZMA_API_STATIC" \
        --extra-ldflags="-static -L$local_dir/lib" \
        --pkg-config=pkg-config --pkg-config-flags=--static \
        --disable-doc --disable-debug --enable-gpl --enable-version3 \
        --disable-everything --disable-autodetect --disable-network \
        --enable-libvorbis --enable-zlib --enable-bzlib --enable-lzma \
        --enable-libdav1d --enable-liblc3 --enable-libcodec2 --enable-libuavs3d --enable-libxevd \
        --enable-protocol=file,pipe --enable-indev=lavfi \
        --enable-demuxers --enable-parsers --enable-bsfs --enable-decoders \
        --enable-encoder=bink2,libvorbis,png,pcm_s16le,pcm_f32le,rawvideo,rvid \
        --enable-muxer=bink2,ogg,wav,pcm_s16le,pcm_f32le,image2,image2pipe,null,rawvideo \
        --enable-filter=aresample,aformat,anull,anullsrc,pan,atrim,asetpts,sine,aevalsrc,color,format,scale,crop,pad,fps,trim,setpts,null,bwdif,setsar,setdar,transpose,hflip,vflip,copy,acopy,channelmap
    for feature in MP3FLOAT_DECODER PCM_F32LE_MUXER LIBVORBIS_ENCODER PNG_ENCODER LAVFI_INDEV \
                   MOV_DEMUXER AVI_DEMUXER MPEGPS_DEMUXER MPEGTS_DEMUXER FLV_DEMUXER RM_DEMUXER \
                   MXF_DEMUXER ASF_DEMUXER MATROSKA_DEMUXER APE_DEMUXER WV_DEMUXER TAK_DEMUXER \
                   TTA_DEMUXER MPC_DEMUXER DSF_DEMUXER SHORTEN_DEMUXER CAF_DEMUXER W64_DEMUXER \
                   H264_DECODER HEVC_DECODER VVC_DECODER VP9_DECODER VP8_DECODER THEORA_DECODER \
                   MPEG2VIDEO_DECODER MPEG4_DECODER WMV3_DECODER VC1_DECODER PRORES_DECODER \
                   RV40_DECODER LIBDAV1D_DECODER LIBLC3_DECODER LIBCODEC2_DECODER \
                   LIBUAVS3D_DECODER LIBXEVD_DECODER AC3_DECODER EAC3_DECODER DCA_DECODER \
                   TRUEHD_DECODER WMALOSSLESS_DECODER ATRAC3_DECODER ATRAC9_DECODER \
                   AMRNB_DECODER AMRWB_DECODER BINK_DECODER BINK2_ENCODER BINK2_DECODER \
                   BINK2_MUXER BINK_DEMUXER BZLIB LZMA BWDIF_FILTER SCALE_FILTER PAD_FILTER \
                   FPS_FILTER RAWVIDEO_ENCODER RAWVIDEO_MUXER; do
        grep -qx "CONFIG_${feature}=yes" ffbuild/config.mak || {
            echo "Missing expected FFmpeg config feature: CONFIG_${feature}" >&2
            exit 1
        }
    done
    make -j"$jobs" HOSTCC=gcc HOSTLD=gcc "ffmpeg$ext" "ffprobe$ext"
    "$strip" "ffmpeg$ext" "ffprobe$ext"
    install -m 755 "ffmpeg$ext" "ffprobe$ext" "$stage/"
)

cp "$script" "$root/scripts/bink2enc-fast.patch" "$root/scripts/xmp_decode.c" "$stage/ffmpeg-source/"
cat src/agpl-3.0.txt "mobipeg-$revision"/COPYING.{GPLv3,LGPLv2.1} \
    libogg-1.3.6/COPYING libvorbis-1.3.7/COPYING zlib-1.4/LICENSE \
    bzip2-1.0.8/LICENSE xz-5.8.5/COPYING xz-5.8.5/COPYING.0BSD \
    dav1d-1.6.0/COPYING liblc3-1.1.3/LICENSE codec2-2.0.0/COPYING \
    uavs3d-1.2/COPYING xevd-0.8.0/COPYING libxmp-4.7.4/docs/COPYING \
    "$license" > "$stage/ffmpeg-LICENSE"
cat > "$stage/ffmpeg-NOTICE" <<NOTICE
SingPack runs the Mobipeg fork of FFmpeg and ffprobe plus xmp-decode as separate programs.
https://github.com/quatric/mobipeg/tree/$revision
Modified with scripts/bink2enc-fast.patch for faster Bink 2 encoding (float DCT,
inverse quantiser tables, direct full-pel SAD, O(1) MV hash table and VLC bit
counting, cached intra/residual plans, mv4 search guard, and 8-slice default).
Built with all native FFmpeg/Mobipeg demuxers, decoders, parsers and bitstream filters
enabled for universal audio, video and image format decoding.

Copyright the FFmpeg and Mobipeg contributors. Includes the AGPLv3 Bink 2
codec derived from Simon Berda's bink2enc and Kostya Shishkov's NihAV.
Statically linked libraries included in these builds:
  - libogg 1.3.6 & libvorbis 1.3.7 (Xiph.org, BSD-3-Clause)
  - zlib 1.4 (zlib License)
  - bzip2 1.0.8 (bzip2 License)
  - xz / liblzma 5.8.5 (0BSD / Public Domain)
  - dav1d 1.6.0 (VideoLAN, BSD-2-Clause) -- AV1 & AVIF decoding
  - liblc3 1.1.3 (Google, Apache-2.0) -- Bluetooth LE Audio LC3 decoding
  - codec2 2.0.0 (LGPL-2.1) -- Codec 2 audio decoding
  - uavs3d 1.2 (BSD-3-Clause) -- AVS3 video decoding
  - xevd 0.8.0 (BSD-3-Clause) -- MPEG-5 EVC video decoding
  - libxmp 4.7.4 (MIT) -- tracker/module audio decoding (xmp-decode helper)
See ffmpeg-LICENSE for full license texts.

The ffmpeg-source folder contains the source archives, bink2enc-fast.patch, xmp_decode.c
and the build script. To rebuild, put the script, patch and xmp_decode.c under scripts/
in a fresh directory, copy the archives into build/ffmpeg/$target/src/ and run:
  bash scripts/ffmpeg.sh $target
See https://ffmpeg.org/ for the upstream project.
NOTICE
