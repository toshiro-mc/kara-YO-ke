"""CLI parsing and JSON progress contracts, without a media conversion."""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from karaoke.__main__ import _normalize_argv, main, parser


class MediaCliTests(unittest.TestCase):
    def invoke(self, *args):
        argv = ["karaoke", *args, "--json-progress"]
        with io.TextIOWrapper(io.BytesIO(), encoding="utf-8") as stdout, \
                patch.object(sys, "stdout", stdout), patch.object(sys, "argv", argv):
            code = main()
            stdout.seek(0)
            return code, [json.loads(line) for line in stdout]

    def batch(self, manifest, *options):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "batch.json"
            path.write_text(json.dumps(manifest), encoding="utf-8-sig")
            return self.invoke("batch", str(path), *options)

    def test_missing_poster_suffix_does_not_consume_a_flag(self):
        for flag in ("--format=kyo", "--image=a.png", "--json-progress", "--unknown", "-h", "--help", "--"):
            with self.subTest(flag=flag), redirect_stderr(io.StringIO()):
                args = ["convert", "song.mp3", "--poster-suffix", flag]
                with self.assertRaises(SystemExit) as exc:
                    parser().parse_args(_normalize_argv(args))
                self.assertEqual(exc.exception.code, 2)
        args = ["render", "song.karaoke", "--poster-suffix=--custom"]
        self.assertEqual(parser().parse_args(_normalize_argv(args)).poster_suffix, "--custom")

    def test_bare_vocals_does_not_consume_source_or_options(self):
        for action, positional, source in (
            ("convert", "source", "01.mp3"), ("render", "project", "."), ("batch", "manifest", "q.json"),
        ):
            for options in (["--include-vocals", source], ["--include-vocals", "--image=a.png", source],
                            [source, "--include-vocals", "--image=a.png"]):
                with self.subTest(action=action, options=options):
                    args = parser().parse_args(_normalize_argv([action, *options]))
                    self.assertIs(args.include_vocals, True)
                    self.assertEqual(getattr(args, positional), Path(source))
                    if "--image=a.png" in options:
                        self.assertEqual(args.image, [Path("a.png")])
        with patch("karaoke.pipeline.convert", return_value=Path("out.kyo")) as convert:
            code, _ = self.invoke("convert", "--include-vocals", "--format=kyo", "a.mp3")
            self.assertEqual(code, 0)
            self.assertTrue(convert.call_args.kwargs["include_vocals"])
            self.assertEqual(convert.call_args.kwargs["vocal_tracks"], ())
            self.assertEqual(convert.call_args.kwargs["output_format"], "kyo")

    def test_render_kyo_explicit_vocals_and_legacy_original(self):
        with patch("karaoke.pipeline.rerender", return_value=Path("out.kyo")) as render:
            base = ("render", "song.karaoke", "--format=kyo")
            for request in ("--include-vocals", "--include-vocals=-7.5;0"):
                code, events = self.invoke(*base, request)
                self.assertEqual(code, 1)
                self.assertIn("--original", events[0]["error"])
            render.assert_not_called()
            for options, expected in (([], Path("a.wav")), (["--include-vocals"], Path("a.wav")),
                                      (["--include-vocals", "off"], None), (["--include-vocals=none"], None)):
                code, _ = self.invoke(*base, "--original=a.wav", *options)
                self.assertEqual(code, 0)
                self.assertEqual(render.call_args.kwargs["original"], expected)

    def test_batch_vocals_for_both_output_orders(self):
        cases = [
            ({}, False, ()), ({"include_vocals": True}, True, (0.0,)),
            ({"include_vocals": [-6, 0]}, True, (-6.0, 0.0)),
            ({"vocal_tracks": [-9]}, True, (-9.0,)),
            ({"include_vocals": False, "vocal_tracks": [-5]}, False, (-5.0,)),
            ({"include_vocals": True, "vocal_tracks": []}, True, ()),
        ]
        for fmt, extra in (("kyo", "mp4"), ("mp4", "kyo")):
            entry = {"source": "a.wav", "output_dir": "out", "format": fmt,
                     "extra_outputs": [{"format": extra, "output_dir": "other"}]}
            with self.subTest(fmt=fmt), patch("karaoke.pipeline.convert_batch", return_value=[]) as run:
                code, _ = self.batch({"items": [entry | spec for spec, _, _ in cases]})
                self.assertEqual(code, 0)
                items = run.call_args.args[0]
                self.assertEqual([(i.include_vocals, i.vocal_tracks) for i in items],
                                 [(inc, tracks) for _, inc, tracks in cases])

    def test_batch_vocal_defaults_and_overrides(self):
        base = {"source": "a.wav", "output_dir": "out"}
        manifest = {"vocal_tracks": [-4, 0], "items": [
            base, base | {"include_vocals": False}, base | {"include_vocals": 0},
            base | {"vocal_tracks": -5.5}, base | {"include_vocals": [-3, 0]},
        ]}
        with patch("karaoke.pipeline.convert_batch", return_value=[]) as run:
            for options, first in (([], (-4, 0)), (["--include-vocals", "-6;0"], (-6, 0))):
                code, _ = self.batch(manifest, *options)
                self.assertEqual(code, 0)
                items = run.call_args.args[0]
                self.assertEqual([i.vocal_tracks for i in items], [first, (), (0,), (-5.5,), (-3, 0)])
                self.assertEqual([i.include_vocals for i in items], [True, False, True, True, True])

    def test_convert_accepts_supported_overrides_outside_the_selected_fields(self):
        with patch("karaoke.pipeline.convert", return_value=Path("out.mp4")) as convert:
            code, events = self.invoke("convert", "song.mp3", "--poster-suffix", "-poster",
                                       "--metadata-fields", "none", "--metadata", "Title=Side A=B",
                                       "--background-mode", "cover", "--image", "fallback.png")
        self.assertEqual(code, 0)
        self.assertEqual(events[-1], {"result": "out.mp4"})
        self.assertEqual(convert.call_args.args[3], [Path("fallback.png")])
        options = convert.call_args.kwargs
        self.assertEqual(options["poster_suffix"], "-poster")
        self.assertEqual(options["metadata_overrides"], {"title": "Side A=B"})
        self.assertEqual(options["metadata_fields"], "none")
        self.assertEqual(options["background_mode"], "cover")

    def test_render_preserves_implicit_field_selection_and_rejects_misspelled_keys(self):
        with patch("karaoke.pipeline.rerender", return_value=Path("out.mp4")) as render:
            code, _ = self.invoke("render", "song.karaoke", "--metadata", "artist=Test")
            self.assertEqual(code, 0)
            self.assertIsNone(render.call_args.kwargs["metadata_fields"])
            code, events = self.invoke("render", "song.karaoke", "--metadata", "arstist=Test")
            self.assertEqual(code, 1)
            self.assertIn("arstist", events[0]["error"])
            render.assert_called_once()

    def test_per_song_settings_override_cli_and_manifest_defaults(self):
        manifest = {
            "poster_suffix": "-art", "background_mode": "default", "images": ["default.jpg"],
            "metadata_fields": ["album"], "metadata": {"album": "Collection", "year": 2024},
            "items": [
                {"source": "a.wav", "output_dir": "out", "index": 4},
                {"source": "b.wav", "output_dir": "out", "index": 8, "images": [],
                 "background_mode": "default", "poster_suffix": None, "metadata_fields": "none",
                 "metadata": {"Album": "Single", "date": "2026-03-04"}},
            ],
        }

        def process(items, progress, done, **kwargs):
            done(0, Path("a.mp4"), "")
            done(1, None, "failed")
            return [(Path("a.mp4"), ""), (None, "failed")]

        with patch("karaoke.pipeline.convert_batch", side_effect=process) as run:
            self.batch(manifest)
            default = run.call_args.args[0][0]
            self.assertEqual(default.poster_suffix, "-art")
            self.assertEqual(default.images, [Path("default.jpg")])
            self.assertEqual(default.metadata_fields, ("album",))

            code, events = self.batch(manifest, "--poster-suffix", "", "--background-mode", "cover",
                                      "--image", "cli.jpg", "--metadata-fields", "title,year")
            self.assertEqual(code, 1)
            self.assertEqual(events[-2:], [{"index": 8, "error": "failed"}, {"batch_done": True}])
            a, b = run.call_args.args[0]
            self.assertEqual((a.poster_suffix, a.background_mode, a.images), ("", "cover", [Path("cli.jpg")]))
            self.assertEqual((b.poster_suffix, b.background_mode, b.images), (None, "default", []))
            self.assertEqual(a.metadata_fields, ("title", "year"))
            self.assertEqual(b.metadata_fields, ())
            self.assertEqual(a.metadata, {"album": "Collection", "year": "2024"})
            self.assertEqual(b.metadata, {"album": "Single", "date": "2026-03-04"})

    def test_invalid_media_options_fail_before_converting(self):
        for settings in ({"images": "photo.png"}, {"metadata_fields": {"comment": False}},
                         {"vocal_tracks": {"-5": False}}, {"include_vocals": "-5;;0"},
                         {"vocal_tracks": ",;"}, {"include_vocals": [True]},
                         {"metadata": {"albmu": "LP"}},
                         {"metadata": {"album": ["LP"]}}, {"metadata": "album=LP"}):
            with self.subTest(settings=settings), patch("karaoke.pipeline.convert_batch") as run:
                code, events = self.batch({"items": [{"source": "a.wav", "output_dir": "out", **settings}]})
                self.assertEqual(code, 1)
                self.assertIn("error", events[0])
                run.assert_not_called()
