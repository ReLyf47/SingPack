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
    file=${3:-${1##*/}}
    if [[ ! -f "src/$file" ]]; then
        curl -fsSL --proto '=https' --retry 5 --retry-all-errors "$1" -o "src/$file.part"
        mv "src/$file.part" "src/$file"
    fi
    echo "$2  src/$file" | sha256sum -c -
    if [[ $file == mobipeg-*.tar.gz ]]; then rm -rf "mobipeg-$revision"; fi
    if [[ $file != *.txt ]]; then tar -xf "src/$file"; fi
    cp "src/$file" "$stage/ffmpeg-source/"
}
revision=6b121ba8ab4ebae3af2c402dcb8ee16b187ec894
fetch "https://codeload.github.com/quatric/mobipeg/tar.gz/$revision" \
    7fdae138c6dba6f061a44c0f44d153f8342fc74a05dab0d028932b8edd41dca8 "mobipeg-$revision.tar.gz"
fetch https://www.gnu.org/licenses/agpl-3.0.txt 0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0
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
    cd "mobipeg-$revision"
    patch -p1 < "$root/scripts/bink2enc-fast.patch"
    ./configure "${cross[@]}" --cc="$cc" --extra-cflags="-O3" --extra-ldflags=-static --pkg-config=pkg-config \
        --pkg-config-flags=--static --disable-doc --disable-debug \
        --enable-gpl --enable-version3 --disable-everything --disable-autodetect --disable-network --enable-libvorbis --enable-zlib \
        --enable-protocol=file,pipe --enable-indev=lavfi \
        --enable-demuxer=bink,mp3,wav,ogg,flac,aac,mov,asf,matroska,aiff,pcm_s16le,pcm_f32le,image2,image2pipe,'image_*_pipe' \
        --enable-parser=mpegaudio,aac,flac,opus,vorbis,png,mjpeg,webp,h264,vp9 \
        --enable-decoder=bink2,mp3,mp3float,mp2,vorbis,flac,aac,alac,opus,wmav1,wmav2,wmapro,'pcm_*',png,mjpeg,bmp,webp,wrapped_avframe,h264,vp9 \
        --enable-encoder=bink2,libvorbis,png,pcm_s16le,pcm_f32le,rawvideo \
        --enable-muxer=bink2,ogg,wav,pcm_s16le,pcm_f32le,image2,image2pipe,null,rawvideo \
        --enable-filter=aresample,aformat,anull,anullsrc,pan,atrim,asetpts,sine,aevalsrc,color,format,scale,crop,pad,fps,trim,setpts,null
    for feature in MP3FLOAT_DECODER PCM_F32LE_MUXER LIBVORBIS_ENCODER PNG_ENCODER LAVFI_INDEV \
                   MOV_DEMUXER H264_DECODER VP9_DECODER SCALE_FILTER PAD_FILTER FPS_FILTER \
                   RAWVIDEO_ENCODER RAWVIDEO_MUXER BINK2_ENCODER BINK2_DECODER BINK2_MUXER BINK_DEMUXER; do
        grep -qx "CONFIG_${feature}=yes" ffbuild/config.mak
    done
    make -j"$jobs" HOSTCC=gcc HOSTLD=gcc "ffmpeg$ext" "ffprobe$ext"
    install -m 755 "ffmpeg$ext" "ffprobe$ext" "$stage/"
)
cp "$script" "$root/scripts/bink2enc-fast.patch" "$stage/ffmpeg-source/"
cat src/agpl-3.0.txt "mobipeg-$revision"/COPYING.{GPLv3,LGPLv2.1} libogg-1.3.6/COPYING libvorbis-1.3.7/COPYING \
    zlib-1.4/LICENSE "$license" > "$stage/ffmpeg-LICENSE"
cat > "$stage/ffmpeg-NOTICE" <<NOTICE
SingPack runs the Mobipeg fork of FFmpeg and ffprobe as separate programs.
https://github.com/quatric/mobipeg/tree/$revision
Modified with scripts/bink2enc-fast.patch for faster Bink 2 encoding (float DCT,
inverse quantiser tables, direct full-pel SAD, O(1) MV hash table and VLC bit
counting, cached intra/residual plans, mv4 search guard, and 8-slice default).
Copyright the FFmpeg and Mobipeg contributors. Includes the AGPLv3 Bink 2
codec derived from Simon Berda's bink2enc and Kostya Shishkov's NihAV.
See ffmpeg-LICENSE for the AGPLv3 and upstream licenses. These builds include libogg 1.3.6
and libvorbis 1.3.7 from Xiph.org and zlib 1.4. See ffmpeg-LICENSE for terms.

The ffmpeg-source folder contains the source archives, bink2enc-fast.patch and the
build script. To rebuild, put the script and patch under scripts/ in a fresh directory.
Copy the archives into build/ffmpeg/$target/src/ and run bash scripts/ffmpeg.sh $target.
See https://ffmpeg.org/ for the upstream project.
NOTICE
