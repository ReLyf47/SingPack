"""Comprehensive tests for universal audio, video and image format support."""

from __future__ import annotations

import http.server
import socketserver
import struct
import tempfile
import threading
import unittest
from pathlib import Path

import autochart
import downloader
import letssing as core
import media_formats
import studio


def _make_minimal_midi(path: Path, *, riff_wrap: bool = False) -> Path:
    """Create a valid Standard MIDI File (or RIFF-wrapped .rmi) with a 3-second melody."""
    # MThd: format 0, 1 track, 480 ticks/quarter
    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
    # Track: title + tempo 120 BPM (500000 us) + 6 quarter notes (3.0s total) + End of Track
    track_events = bytearray()
    title = b"Synth Melody"
    track_events += b"\x00\xFF\x03" + bytes([len(title)]) + title
    track_events += b"\x00\xFF\x51\x03\x07\xA1\x20"  # 500000 us/quarter
    for pitch in (60, 62, 64, 65, 67, 69):
        track_events += bytes([0x00, 0x90, pitch, 100])
        # delta 480 = 0x83 0x60 in VLQ
        track_events += bytes([0x83, 0x60, 0x80, pitch, 0])
    track_events += b"\x00\xFF\x2F\x00"
    track = b"MTrk" + struct.pack(">I", len(track_events)) + bytes(track_events)
    smf = header + track
    if riff_wrap:
        data_chunk = b"data" + struct.pack("<I", len(smf)) + smf
        if len(data_chunk) % 2:
            data_chunk += b"\x00"
        payload = b"RMID" + data_chunk
        smf = b"RIFF" + struct.pack("<I", len(payload)) + payload
    path.write_bytes(smf)
    return path


def _make_minimal_mod(path: Path) -> Path:
    """Create a valid 4-channel ProTracker .mod module (playable by libxmp/xmp-decode)."""
    buf = bytearray()
    # 20-byte song title
    buf += b"Tracker Test".ljust(20, b"\x00")
    # 31 sample headers (30 bytes each); sample 1 has 64 words (128 bytes) sine-like waveform
    for i in range(31):
        name = (f"smp{i + 1}".encode() if i == 0 else b"").ljust(22, b"\x00")
        length_words = 64 if i == 0 else 0
        finetune = 0
        volume = 64 if i == 0 else 0
        loop_start = 0
        loop_len = 64 if i == 0 else 1
        buf += name + struct.pack(">HBBHH", length_words, finetune, volume, loop_start, loop_len)
    # Song length = 1 pattern, restart = 127, 128-byte pattern order table (pattern 0)
    buf += bytes([1, 127]) + bytes([0] * 128)
    # ProTracker 4-channel magic
    buf += b"M.K."
    # 1 pattern: 64 rows x 4 channels x 4 bytes = 1024 bytes
    pattern = bytearray(1024)
    # Place C-3 (period 214 = 0x0D6) with sample 1 on channel 0 at rows 0, 16, 32, 48
    for row in (0, 16, 32, 48):
        off = row * 16
        # ProTracker note encoding: (s_hi & 0xF0) | (period >> 8), period & 0xFF, (s_lo << 4) | eff, param
        period = 214
        pattern[off] = period >> 8
        pattern[off + 1] = period & 0xFF
        pattern[off + 2] = 0x10  # sample 1, effect 0
        pattern[off + 3] = 0x00
    buf += pattern
    # Sample 1 PCM data: 128 signed 8-bit bytes of a clean wave
    import math
    smp = bytes(int(100 * math.sin(2 * math.pi * k / 32.0)) & 0xFF for k in range(128))
    buf += smp
    path.write_bytes(bytes(buf))
    return path


class UniversalFormatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pack = self.root / "pack"
        studio.dispatch("create", {"pack": str(self.pack)})
        self.ffmpeg = core.require_ffmpeg()
        self.sys_ff = Path("/usr/bin/ffmpeg") if Path("/usr/bin/ffmpeg").is_file() else None

    def test_bundled_ffmpeg_universal_codecs_and_demuxers(self):
        decs = media_formats.supported_decoders(self.ffmpeg)
        # Verify vast decoder coverage across free, proprietary, open-source and abandoned formats.
        self.assertGreater(len(decs), 400)
        for codec in (
            # Modern & mainstream video
            "h264", "hevc", "vvc", "libdav1d", "av1", "vp8", "vp9", "theora",
            "mpeg1video", "mpeg2video", "mpeg4",
            # Proprietary, broadcast, cinema & abandoned video
            "wmv1", "wmv2", "wmv3", "vc1", "rv10", "rv20", "rv30", "rv40", "rv60",
            "prores", "dnxhd", "cfhd", "dvvideo", "mjpeg", "jpeg2000", "cinepak",
            "indeo3", "indeo5", "svq1", "svq3", "qtrle", "flv",
            "binkvideo", "bink2video", "smackvideo", "roqvideo", "flic",
            "ffv1", "huffyuv", "utvideo", "lagarith", "magicyuv",
            "libuavs3d", "libxevd", "gif", "apng", "webp",
            # Mainstream, lossless, hi-res, proprietary, telecom, game & abandoned audio
            "mp1", "mp2", "mp3", "aac", "alac", "flac", "vorbis", "opus", "speex",
            "wmav1", "wmav2", "wmapro", "wmalossless", "wmavoice",
            "ac3", "eac3", "dca", "truehd", "mlp",
            "ape", "wavpack", "tta", "tak", "shorten", "mpc7", "mpc8",
            "amrnb", "amrwb", "gsm", "gsm_ms", "ilbc", "g722", "g723_1", "g726", "g729",
            "cook", "sipr", "ra_144", "ra_288", "ralf",
            "atrac1", "atrac3", "atrac3p", "atrac9",
            "dsd_lsbf", "dsd_msbf", "twinvq", "metasound", "nellymoser",
            "qdm2", "mace3", "mace6", "adpcm_adx", "hca", "binkaudio_dct", "smackaudio",
            "bonk", "osq", "rka", "qoa", "dfpwm", "sbc", "aptx", "aptx_hd",
            "liblc3", "libcodec2", "pcm_s16le", "pcm_f32le", "pcm_mulaw", "pcm_alaw",
        ):
            self.assertIn(codec, decs, f"Missing expected decoder: {codec}")

        # Bundled xmp-decode helper must exist for tracker/module formats.
        xmp = media_formats.find_xmp_decode(self.ffmpeg)
        self.assertIsNotNone(xmp, "Bundled xmp-decode helper not found")

    def test_file_picker_registries_and_show_all_toggle(self):
        media_dir = self.root / "library"
        media_dir.mkdir()
        sample_files = (
            "a.mp3", "b.ape", "c.dsf", "d.mid", "e.xm", "f.brstm", "g.wma", "h.ac3",
            "v1.mkv", "v2.avi", "v3.rmvb", "v4.vob", "v5.bik", "v6.mxf", "v7.ts",
            "img.tiff", "img2.avif", "weird.customext", "noextension",
        )
        for name in sample_files:
            (media_dir / name).write_bytes(b"data")

        audio_list = [e["name"] for e in studio.desktop("browse", {"path": str(media_dir), "kind": "audio"})["entries"]]
        for expected in ("a.mp3", "b.ape", "c.dsf", "d.mid", "e.xm", "f.brstm", "g.wma", "h.ac3"):
            self.assertIn(expected, audio_list)
        self.assertNotIn("v1.mkv", audio_list)
        self.assertNotIn("noextension", audio_list)

        video_list = [e["name"] for e in studio.desktop("browse", {"path": str(media_dir), "kind": "video"})["entries"]]
        for expected in ("v1.mkv", "v2.avi", "v3.rmvb", "v4.vob", "v5.bik", "v6.mxf", "v7.ts"):
            self.assertIn(expected, video_list)
        self.assertNotIn("a.mp3", video_list)

        cover_list = [e["name"] for e in studio.desktop("browse", {"path": str(media_dir), "kind": "cover"})["entries"]]
        self.assertIn("img.tiff", cover_list)
        self.assertIn("img2.avif", cover_list)

        # Show all files reveals extensionless, custom and video-as-audio files.
        all_list = [e["name"] for e in studio.desktop(
            "browse", {"path": str(media_dir), "kind": "audio", "show_all": True}
        )["entries"]]
        for expected in ("a.mp3", "v1.mkv", "weird.customext", "noextension"):
            self.assertIn(expected, all_list)

    def test_midi_kar_rmi_and_tracker_mod_end_to_end(self):
        midi = _make_minimal_midi(self.root / "Band - Midi Song.mid")
        rmi = _make_minimal_midi(self.root / "Band - Riff Midi.rmi", riff_wrap=True)
        kar = _make_minimal_midi(self.root / "Band - Karaoke.kar")
        mod = _make_minimal_mod(self.root / "Scene - Tracker Tune.mod")

        for idx, audio_path in enumerate((midi, rmi, kar, mod)):
            info = studio.desktop("probe-audio", {"audio": str(audio_path)})
            self.assertTrue(info["title"], f"probe-audio returned empty title for {audio_path.name}")
            dur = core.probe_duration(audio_path)
            self.assertGreater(dur, 0.5, f"Bad duration for {audio_path.name}")

            # Verify Auto chart decoding works (isolate=False skips Spleeter for fast CI).
            samples, _, _ = autochart.decode_stems(audio_path, studio.MODELS, isolate=False)
            self.assertGreater(len(samples), autochart.RATE // 2)

            # Verify full song import into pack + GP4 + pack check.
            draft = (
                f"#TITLE:Track {idx}\n#ARTIST:Tester\n#MP3:{audio_path.name}\n"
                f"#BPM:120\n#GAP:0\n: 0 8 0 Hello\nE\n"
            )
            res = studio.desktop("commit-draft", {
                "pack": str(self.pack), "audio": str(audio_path), "video": "", "cover": "",
                "id": f"SpecialAudio{idx}", "text": draft, "genre": "Pop", "difficulty": "Easy",
                "gender": "Both", "theme": "Love", "start": "0", "transpose": "",
                "coop": False, "bonus": True, "no_lyrics": False,
            })
            self.assertEqual(len(res["songs"]), idx + 1)
            self.assertTrue((self.pack / f"Songs/audio/SpecialAudio{idx}.ogg").is_file())
            self.assertTrue((self.pack / f"Songs/audio_preview/SpecialAudio{idx}_preview.ogg").is_file())

        self.assertFalse(studio.dispatch("check", {"pack": str(self.pack)})["issues"])

    def test_diverse_audio_formats_via_ffmpeg_and_extensionless(self):
        if not self.sys_ff:
            self.skipTest("System ffmpeg needed to synthesize test samples across proprietary/legacy encoders")

        samples = [
            ("tone.flac", ["-c:a", "flac"]),
            ("tone.mp3", ["-c:a", "libmp3lame"]),
            ("tone.opus", ["-c:a", "libopus"]),
            ("tone.aac", ["-c:a", "aac", "-f", "adts"]),
            ("tone.m4a", ["-c:a", "alac"]),
            ("tone.aiff", ["-c:a", "pcm_s16be"]),
            ("tone.wma", ["-c:a", "wmav2"]),
            ("tone.ac3", ["-c:a", "ac3"]),
            ("tone.eac3", ["-c:a", "eac3"]),
            ("tone.wv", ["-c:a", "wavpack"]),
            ("tone.tta", ["-c:a", "tta"]),
            ("tone.au", ["-c:a", "pcm_mulaw"]),
            ("tone.voc", ["-c:a", "pcm_u8"]),
            ("tone.w64", ["-c:a", "pcm_s16le"]),
            ("tone.mp2", ["-c:a", "mp2"]),
            ("tone.spx", ["-c:a", "libspeex", "-ar", "16000", "-ac", "1"]),
            ("tone.amr", ["-c:a", "libopencore_amrnb", "-ar", "8000", "-ac", "1", "-b:a", "12.2k"]),
            ("tone.gsm", ["-c:a", "libgsm", "-ar", "8000", "-ac", "1", "-f", "gsm"]),
            ("tone.caf", ["-c:a", "pcm_s16le"]),
            ("tone.mka", ["-c:a", "libvorbis"]),
            ("audio_in_video.avi", ["-f", "lavfi", "-i", "color=c=red:s=160x120:r=25:d=3",
                                    "-c:v", "mpeg4", "-c:a", "mp2"]),
            ("extensionless_audio", ["-c:a", "flac", "-f", "flac"]),
        ]

        tested = 0
        for idx, (filename, enc_args) in enumerate(samples):
            src = self.root / filename
            cmd = [str(self.sys_ff), "-y", "-v", "error",
                   "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                   *enc_args, str(src)]
            try:
                core.run(cmd)
            except core.BuildError:
                continue  # Skip only if host /usr/bin/ffmpeg lacks that specific encoder.
            tested += 1
            dur = core.probe_duration(src)
            self.assertGreater(dur, 2.0, f"Duration probe failed for {filename}")
            tags = autochart.audio_tags(src)
            self.assertIsInstance(tags, dict)
            out_ogg = self.root / f"out_{idx}.ogg"
            out_prev = self.root / f"prev_{idx}.ogg"
            core.encode_audio(self.ffmpeg, src, out_ogg, dur)
            core.encode_preview(self.ffmpeg, src, out_prev, 1.0)
            self.assertTrue(out_ogg.is_file() and out_ogg.stat().st_size > 500)
            self.assertTrue(out_prev.is_file() and out_prev.stat().st_size > 200)

        self.assertGreaterEqual(tested, 15, "Expected at least 15 distinct audio formats to be synthesized and converted")

    def test_diverse_video_formats_to_bink2(self):
        if not self.sys_ff:
            self.skipTest("System ffmpeg needed to synthesize diverse video formats")

        videos = [
            ("vid_h264.mp4", ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]),
            ("vid_hevc.mkv", ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]),
            ("vid_av1.webm", ["-c:v", "libsvtav1", "-preset", "12", "-pix_fmt", "yuv420p"]),
            ("vid_vp8.webm", ["-c:v", "libvpx", "-b:v", "200k", "-pix_fmt", "yuv420p"]),
            ("vid_vp9.mkv", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-pix_fmt", "yuv420p"]),
            ("vid_theora.ogv", ["-c:v", "libtheora", "-q:v", "4", "-pix_fmt", "yuv420p"]),
            ("vid_mpeg2_interlaced.mpg", ["-c:v", "mpeg2video", "-flags", "+ilme+ildct", "-aspect", "16:9", "-pix_fmt", "yuv420p"]),
            ("vid_mpeg4.avi", ["-c:v", "mpeg4", "-pix_fmt", "yuv420p"]),
            ("vid_wmv.wmv", ["-c:v", "wmv2", "-pix_fmt", "yuv420p"]),
            ("vid_flv.flv", ["-c:v", "flv1", "-pix_fmt", "yuv420p"]),
            ("vid_prores.mov", ["-c:v", "prores", "-pix_fmt", "yuv422p10le"]),
            ("vid_mjpeg.avi", ["-c:v", "mjpeg"]),
            ("vid_ffv1.mkv", ["-c:v", "ffv1", "-pix_fmt", "yuv420p"]),
            ("vid_ts.ts", ["-c:v", "mpeg2video", "-pix_fmt", "yuv420p"]),
            ("vid_gif.gif", []),
            ("vid_y4m.y4m", ["-pix_fmt", "yuv420p"]),
        ]

        tested = 0
        for idx, (filename, enc_args) in enumerate(videos):
            src = self.root / filename
            try:
                core.run([
                    str(self.sys_ff), "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=2",
                    *enc_args, str(src),
                ])
            except core.BuildError:
                continue
            tested += 1
            dst_bk2 = self.pack / "Songs/videos" / f"TestVid{idx}.bk2"
            core.write_video(self.ffmpeg, self.ffmpeg, src, dst_bk2, 2.0, bitrate=80000)
            self.assertTrue(dst_bk2.is_file())
            hdr = dst_bk2.read_bytes()[:48]
            self.assertEqual(hdr[:4], b"KB2j", f"Invalid KB2j header for {filename}")
            w, h, fps_n, fps_d = struct.unpack_from("<4I", hdr, 20)
            self.assertEqual((w, h, fps_n, fps_d), (1280, 720, 25, 1))
            # Verify bundled Mobipeg decodes the resulting Bink 2 without errors.
            core.run([self.ffmpeg, "-v", "error", "-xerror", "-f", "bink", "-i", str(dst_bk2),
                      "-c:v", "rawvideo", "-f", "null", "-"])

        self.assertGreaterEqual(tested, 12, "Expected at least 12 distinct video formats to be encoded to Bink 2")

    def test_direct_url_accepts_hevc_mkv_and_rejects_playlists(self):
        if not self.sys_ff:
            self.skipTest("System ffmpeg needed to synthesize HEVC MKV sample")

        mkv = self.root / "hevc_song.mkv"
        core.run([
            str(self.sys_ff), "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "ac3", str(mkv),
        ])
        mkv_bytes = mkv.read_bytes()
        m3u8_bytes = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:2.0,\n/etc/passwd\n#EXT-X-ENDLIST\n"

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):
                if self.path == "/evil.m3u8":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(m3u8_bytes)))
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/x-matroska")
                self.send_header("Content-Length", str(len(mkv_bytes)))
                self.end_headers()

            def do_GET(self):
                self.do_HEAD()
                self.wfile.write(m3u8_bytes if self.path == "/evil.m3u8" else mkv_bytes)

            def log_message(self, *_args):
                pass

        with socketserver.TCPServer(("127.0.0.1", 0), Handler) as srv:
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                res = studio.desktop("download", {
                    "pack": str(self.pack), "provider": "url",
                    "source": f"http://127.0.0.1:{port}/Artist%20-%20HEVC%20Clip.mkv",
                })
                self.assertTrue(Path(res["audio"]).is_file())
                # HEVC video must be retained (no longer rejected by old vp9/h264 allowlist!).
                self.assertTrue(res["video"] and Path(res["video"]).is_file())
                self.assertNotIn("Video codec unavailable", res["status"])

                # Untrusted HLS playlist must STILL be rejected safely!
                with self.assertRaises(ValueError):
                    studio.desktop("download", {
                        "pack": str(self.pack), "provider": "url",
                        "source": f"http://127.0.0.1:{port}/evil.m3u8",
                    })
            finally:
                srv.shutdown()


if __name__ == "__main__":
    unittest.main()
