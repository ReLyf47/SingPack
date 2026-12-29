#!/usr/bin/env bash
# On x86-64 Linux, install CMake, Ninja, make, NASM, pkg-config, musl-gcc and
# x86_64-w64-mingw32-gcc. Set RUNTIME_LICENSE if the musl/MinGW notices aren't
# under /usr/share/licenses. Run scripts/ffmpeg.sh linux or scripts/ffmpeg.sh windows.
set -euo pipefail
script=$(realpath "$0")
root=$(dirname "$(dirname "$script")")
target=${1:?Specify linux or windows}
stage="$root/build/tools/$target"
case "$target" in
    linux)   cc=musl-gcc; ext=; system=Linux; cross=()
             runtime=musl/COPYRIGHT ;;
    windows) cc=x86_64-w64-mingw32-gcc; ext=.exe; system=Windows
             cross=(--enable-cross-compile --target-os=mingw32 --arch=x86_64 --cross-prefix=x86_64-w64-mingw32-)
             runtime=mingw-w64-crt/COPYING.MinGW-w64-runtime.txt ;;
    *) exit 2 ;;
esac
license=$(realpath "${RUNTIME_LICENSE:-/usr/share/licenses/$runtime}")
test -s "$license"
mkdir -p "$root/build/ffmpeg/$target/src" "$stage/ffmpeg-source"
cd "$root/build/ffmpeg/$target"
jobs=${JOBS:-3}
fetch() {
    file=${1##*/}
    if [[ ! -f "src/$file" ]]; then
        curl -fsSL --proto '=https' --retry 5 --retry-all-errors "$1" -o "src/$file.part"
        mv "src/$file.part" "src/$file"
    fi
    echo "$2  src/$file" | sha256sum -c -
    tar -xf "src/$file"
    cp "src/$file" "$stage/ffmpeg-source/"
}
fetch https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz 1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433
fetch https://downloads.xiph.org/releases/ogg/libogg-1.3.6.tar.xz 5c8253428e181840cd20d41f3ca16557a9cc04bad4a3d04cce84808677fa1061
fetch https://downloads.xiph.org/releases/vorbis/libvorbis-1.3.7.tar.xz b33cc4934322bcbf6efcbacf49e3ca01aadbea4114ec9589d1b1e9d20f72954b
fetch https://zlib.net/fossils/zlib-1.4.tar.gz 02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584

export PKG_CONFIG_LIBDIR="$PWD/local/lib/pkgconfig" PKG_CONFIG_PATH=
for dep in libogg-1.3.6 libvorbis-1.3.7 zlib-1.4; do
    cmake -G Ninja -S "$dep" -B "$dep/build" -DCMAKE_SYSTEM_NAME="$system" \
        -DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY -DCMAKE_INSTALL_PREFIX="$PWD/local" -DCMAKE_INSTALL_LIBDIR=lib \
        -DCMAKE_C_COMPILER="$cc" -DCMAKE_EXE_LINKER_FLAGS=-static \
        -DCMAKE_POLICY_VERSION_MINIMUM=3.10 -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTING=OFF -DINSTALL_DOCS=OFF \
        -DZLIB_BUILD_SHARED=OFF -DZLIB_BUILD_TESTING=OFF
    cmake --build "$dep/build" --parallel "$jobs" --target install
done
# On MinGW zlib installs libzs.a, while its zlib.pc asks pkg-config for -lz.
if [[ -f local/lib/libzs.a ]]; then ln -sf libzs.a local/lib/libz.a; fi

(
    cd ffmpeg-9.1
    ./configure "${cross[@]}" --cc="$cc" --extra-ldflags=-static --pkg-config=pkg-config \
        --pkg-config-flags=--static --disable-doc --disable-debug --enable-small \
        --disable-everything --disable-autodetect --disable-network --enable-libvorbis --enable-zlib \
        --enable-protocol=file,pipe --enable-indev=lavfi \
        --enable-demuxer=mp3,wav,ogg,flac,aac,mov,asf,matroska,aiff,pcm_s16le,pcm_f32le,image2,image2pipe,'image_*_pipe' \
        --enable-parser=mpegaudio,aac,flac,opus,vorbis,png,mjpeg,webp,h264,vp9 \
        --enable-decoder=mp3,mp3float,mp2,vorbis,flac,aac,alac,opus,wmav1,wmav2,wmapro,'pcm_*',png,mjpeg,bmp,webp,wrapped_avframe,h264,vp9 \
        --enable-encoder=libvorbis,png,pcm_s16le,pcm_f32le,rawvideo \
        --enable-muxer=ogg,wav,pcm_s16le,pcm_f32le,image2,image2pipe,null,rawvideo \
        --enable-filter=aresample,aformat,anull,anullsrc,pan,atrim,asetpts,sine,aevalsrc,color,format,scale,crop,pad,fps,trim,setpts,null
    for feature in MP3FLOAT_DECODER PCM_F32LE_MUXER LIBVORBIS_ENCODER PNG_ENCODER LAVFI_INDEV \
                   MOV_DEMUXER H264_DECODER VP9_DECODER SCALE_FILTER PAD_FILTER FPS_FILTER \
                   RAWVIDEO_ENCODER RAWVIDEO_MUXER; do
        grep -qx "CONFIG_${feature}=yes" ffbuild/config.mak
    done
    make -j"$jobs" HOSTCC=gcc HOSTLD=gcc "ffmpeg$ext" "ffprobe$ext"
    install -m 755 "ffmpeg$ext" "ffprobe$ext" "$stage/"
)
cp "$script" "$stage/ffmpeg-source/"
cat ffmpeg-9.1/COPYING.LGPLv2.1 libogg-1.3.6/COPYING libvorbis-1.3.7/COPYING \
    zlib-1.4/LICENSE "$license" > "$stage/ffmpeg-LICENSE"
cat > "$stage/ffmpeg-NOTICE" <<NOTICE
SingPack runs FFmpeg and ffprobe 9.1 as separate programs. Copyright the FFmpeg
developers, licensed under LGPL 2.1 or later. These builds include libogg 1.3.6
and libvorbis 1.3.7 from Xiph.org and zlib 1.4. See ffmpeg-LICENSE for terms.

The ffmpeg-source folder contains unmodified source archives and the build
script. To rebuild, put the script at scripts/ffmpeg.sh in a fresh directory.
Copy the archives into build/ffmpeg/$target/src/ and run bash scripts/ffmpeg.sh $target.
See https://ffmpeg.org/ for the upstream project.
NOTICE
