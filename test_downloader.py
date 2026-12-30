"""Offline desktop download checks with real yt-dlp transfers and synthetic media."""

import http.server
import io
import json
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from yt_dlp import YoutubeDL
from yt_dlp.networking import Response

import studio


ITEM = dict(identifier="sample", title="Check", creator="CI", mediatype="audio",
            licenseurl="https://creativecommons.org/publicdomain/zero/1.0/")


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pack = self.root / "pack"
        self.form = dict(pack=str(self.pack), provider="archive", source="sample", online=False)
        studio.dispatch("create", self.form)

    def test_youtube_search_does_not_download(self):
        video = dict(videoId="abcdefghijk", title={"simpleText": "Test Artist - Test Song (Official Video)"},
                     ownerText={"simpleText": "Uploader"}, lengthSeconds="122")
        videos = [video, dict(video, videoId="abcdefghijk&list=bad"), dict(video, videoId="short")]
        section = {"contents": [{"itemSectionRenderer": {"contents": [{"videoRenderer": v} for v in videos]}}]}
        data = {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"sectionListRenderer": section}}}}
        page = f"<script>var ytInitialData = {json.dumps(data)};</script>".encode()
        with patch("downloader.read_page", return_value=page) as read, patch.object(YoutubeDL, "dl") as dl:
            result = studio.desktop("search", dict(provider="youtube", query="Test & Song"))
            row, = result["results"]
            self.assertEqual(row["source"], "https://www.youtube.com/watch?v=abcdefghijk")
            self.assertEqual((row["artist"], row["track"]), ("Test Artist", "Test Song"))
            self.assertIn("2:02", row["details"])
            with self.assertRaisesRegex(ValueError, "Internet Archive"):
                studio.desktop("download", dict(self.form, provider="youtube", source=row["source"]))
            read.assert_called_once_with("https://www.youtube.com/results?search_query=Test+%26+Song&hl=en", "YouTube")
            dl.assert_not_called()

    def test_search_rechecks_permission_and_track(self):
        restricted = dict(ITEM, licenseurl="https://example.com")
        with patch("downloader.catalog", return_value={"response": {"docs": [ITEM, restricted]}}):
            row, = studio.desktop("search", dict(self.form, query="Check"))["results"]
            self.assertEqual(row["source"], "sample")
        files = [dict(name=name, size="12") for name in ("one.wav", "two.wav", "../unsafe.mp3")]
        files.append(dict(name="one.mp3", original="one.wav", size=10))
        with patch("downloader.catalog", return_value=dict(metadata=ITEM, files=files)) as request:
            results = studio.desktop("download", self.form)["results"]
            self.assertEqual([r["source"] for r in results], ["sample/one.wav", "sample/two.wav"])
            request.return_value["metadata"] = restricted
            with self.assertRaisesRegex(ValueError, "CC0"):
                studio.desktop("download", dict(self.form, source=results[0]["source"]))
        self.assertFalse((self.root / "SingPack Downloads").exists())

    def test_download_draft_and_cleanup(self):
        ffmpeg = studio.core.require_ffmpeg()
        audio, cover = self.root / "tone.wav", self.root / "test.png"
        studio.core.run([ffmpeg, "-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(audio)])
        studio.core.run([ffmpeg, "-f", "lavfi", "-i", "color=c=blue:s=64x64", "-frames:v", "1", str(cover)])
        media = {"test 1.wav": audio.read_bytes(), "cover.png": cover.read_bytes(), "test 1.lrc": b"[00:00.00]Test"}
        files = [dict(name=name, source="original", size=str(len(data))) for name, data in media.items()]

        def respond(req):
            self.assertTrue(req.url.startswith("https://archive.org/download/sample/"))
            body = media[unquote(req.url.split("/")[-1])]
            return Response(io.BytesIO(body), req.url, {"Content-Length": str(len(body))})

        with patch("downloader.catalog", return_value=dict(metadata=ITEM, files=files)), \
                patch.object(YoutubeDL, "urlopen", side_effect=respond):
            saved = studio.desktop("download", self.form)
            folder = Path(saved["audio"]).parent
            self.assertEqual(folder.parent, self.root / "SingPack Downloads")
            self.assertTrue(Path(saved["cover"]).is_file())
            self.assertNotIn("failed", saved["status"])
            media["test 1.wav"] = b"partial"
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                studio.desktop("download", self.form)
            self.assertEqual(list(folder.parent.iterdir()), [folder])
        form = dict(self.form, **saved)
        draft = studio.desktop("autochart", form)
        self.assertIn("Using local .lrc", draft["status"])
        song = studio.desktop("save-chart", dict(form, text="\n".join(draft["lines"])))
        self.assertEqual((song["audio"], song["cover"]), (saved["audio"], saved["cover"]))
        self.assertFalse(studio.dispatch("pack", form)["songs"])
        studio.dispatch("add", dict(song, pack=form["pack"]))
        self.assertFalse(studio.dispatch("check", form)["issues"])
        self.assertNotIn("SingPack Downloads", (self.pack / "Project.gp4").read_text())

    def test_direct_url_nas_download_and_guards(self):
        ffmpeg = studio.core.require_ffmpeg()
        wav = self.root / "nas.wav"
        studio.core.run([ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(wav)])
        wav_bytes = wav.read_bytes()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):
                if self.path == "/page":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Disposition", 'attachment; filename="NAS Artist - NAS Song.wav"')
                self.send_header("Content-Length", str(len(wav_bytes)))
                self.end_headers()

            def do_GET(self):
                self.do_HEAD()
                if self.path == "/page":
                    self.wfile.write(b"<!doctype html><html><body>hi</body></html>")
                else:
                    self.wfile.write(wav_bytes)

            def log_message(self, *_args):
                pass

        with socketserver.TCPServer(("127.0.0.1", 0), Handler) as srv:
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                # Extensionless NAS stream URL with Content-Disposition + progress hooks.
                events = []
                res = studio.desktop(
                    "download",
                    {"pack": str(self.pack), "provider": "url", "source": f"http://127.0.0.1:{port}/stream?id=7"},
                    progress=lambda v, st="", det="", indeterminate=False: events.append((v, st, det)),
                )
                self.assertEqual(res["artist"], "NAS Artist")
                self.assertEqual(res["title"], "NAS Song")
                self.assertTrue(Path(res["audio"]).is_file())
                self.assertTrue(Path(res["cover"]).is_file())
                self.assertEqual(res["video"], "")
                self.assertEqual(events[-1][0], 1.0)

                # Web page URL is rejected cleanly without leaking an empty folder.
                before = set((self.root / "SingPack Downloads").iterdir())
                with self.assertRaisesRegex(ValueError, "web page"):
                    studio.desktop(
                        "download",
                        {"pack": str(self.pack), "provider": "url", "source": f"http://127.0.0.1:{port}/page"},
                    )
                self.assertEqual(set((self.root / "SingPack Downloads").iterdir()), before)
            finally:
                srv.shutdown()

        # YouTube and non-HTTP schemes are rejected without downloading.
        for bad, pattern in (
            ("https://www.youtube.com/watch?v=abcdefghijk", "YouTube"),
            ("https://youtu.be/abcdefghijk", "YouTube"),
            ("file:///etc/passwd", "http:// or https://"),
        ):
            with self.assertRaisesRegex(ValueError, pattern):
                studio.desktop("download", {"pack": str(self.pack), "provider": "url", "source": bad})

        # Direct archive.org/details/<id> URL delegates to the CC0/public-domain archive downloader.
        with patch("downloader.download", return_value={"title": "PD"}) as dl_archive:
            out = studio.desktop(
                "download",
                {"pack": str(self.pack), "provider": "url", "source": "https://archive.org/details/sample"},
            )
            self.assertEqual(out, {"title": "PD"})
            dl_archive.assert_called_once()
            self.assertEqual(dl_archive.call_args.args[0], "sample")
