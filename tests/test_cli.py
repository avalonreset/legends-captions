"""Smoke and security regression tests proving the installed CLI entry points work end to end."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from legends_captions import __version__
from legends_captions.ass_builder import (
    AssEvent,
    AssStyle,
    ass_time,
    build_ass_document,
    escape_ass,
    escape_ffmpeg_ass_filter,
    format_ffmpeg_ass_filtergraph,
)
from legends_captions.cli import (
    _ffmpeg_version_advisory,
    _is_symlink_or_junction,
    _parse_ffmpeg_filters,
    _parse_tool_version,
    _read_safe_text_file,
    _tokens_from_json_payload,
    _write_safe_file,
    build_parser,
    load_config,
    main,
    resolve_project_root,
)


class CliSmokeTests(unittest.TestCase):
    def run_main(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_doctor_reports_json(self) -> None:
        code, out, _ = self.run_main(["doctor"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["project"], "Legends Captions")
        self.assertIn("config_profile", report)
        self.assertIn("source_checkout", report)

    def test_wheel_install_project_root_does_not_resolve_into_venv_lib(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp) / "venv" / "Lib"
            fake_root.mkdir(parents=True)
            with mock.patch("legends_captions.cli._CANDIDATE_REPO_ROOT", fake_root):
                resolved = resolve_project_root()
                self.assertEqual(resolved, Path.cwd().resolve())

    def test_policy_report_lists_rules(self) -> None:
        code, out, _ = self.run_main(["policy-report"])
        self.assertEqual(code, 0)
        rules = json.loads(out)
        self.assertGreater(len(rules), 0)
        self.assertIn("match", rules[0])

    def test_normalize_applies_policy(self) -> None:
        code, out, _ = self.run_main(["normalize", "low", "raw."])
        self.assertEqual(code, 0)
        self.assertIn("LoRA", out)

    def test_normalize_manifest_shape(self) -> None:
        code, out, _ = self.run_main(["normalize", "--manifest", "hello", "world"])
        self.assertEqual(code, 0)
        manifest = json.loads(out)
        self.assertEqual(manifest["normalized_text"], "hello world")

    def test_render_ass_inline_text(self) -> None:
        code, out, _ = self.run_main(["render-ass", "--uppercase", "low", "raw", "teaches"])
        self.assertEqual(code, 0)
        self.assertIn("[Script Info]", out)
        self.assertIn("Dialogue: 0,", out)
        self.assertIn("LORA", out)

    def test_render_ass_json_input_and_outputs_and_overwrite_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            input_path = tmp_dir / "words.json"
            ass_path = tmp_dir / "captions.ass"
            manifest_path = tmp_dir / "manifest.json"
            input_path.write_text(
                json.dumps(
                    {
                        "words": [
                            {"text": "low", "start": 0.0, "end": 0.3},
                            {"text": "raw", "start": 0.3, "end": 0.6},
                            {"text": "teaches", "start": 0.6, "end": 1.0},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            code, out, _ = self.run_main(
                [
                    "render-ass",
                    "--input",
                    str(input_path),
                    "--output",
                    str(ass_path),
                    "--manifest-output",
                    str(manifest_path),
                    "--uppercase",
                ]
            )
            self.assertEqual(code, 0)
            receipt = json.loads(out)
            self.assertEqual(receipt["status"], "ok")
            self.assertEqual(receipt["caption_text"], "LORA TEACHES")
            self.assertTrue(ass_path.is_file())
            self.assertTrue(manifest_path.is_file())
            self.assertIn(
                "Dialogue: 0,0:00:00.00,0:00:00.60,LegendsActive,,0,0,0,,LORA",
                ass_path.read_text(encoding="utf-8"),
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["normalized_text"], "LoRA teaches")

            # Fail closed on second write without --overwrite
            code2, _, err2 = self.run_main(
                [
                    "render-ass",
                    "--input",
                    str(input_path),
                    "--output",
                    str(ass_path),
                    "--uppercase",
                ]
            )
            self.assertEqual(code2, 2)
            self.assertIn("--overwrite", err2)

            # Succeed when --overwrite is supplied
            code3, _, _ = self.run_main(
                [
                    "render-ass",
                    "--input",
                    str(input_path),
                    "--output",
                    str(ass_path),
                    "--manifest-output",
                    str(manifest_path),
                    "--overwrite",
                    "--uppercase",
                ]
            )
            self.assertEqual(code3, 0)

    def test_ffmpeg_filter_escapes_windows_colons_and_rejects_injection(self) -> None:
        self.assertEqual(len(escape_ffmpeg_ass_filter("'")), 6)
        escaped = escape_ffmpeg_ass_filter(r"C:\work\clip[1],test's;final.ass")
        self.assertEqual(escaped, r"C\:\\work\\clip\[1\]\,test'" + "\\" * 3 + r"''s\;final.ass")
        fg = format_ffmpeg_ass_filtergraph(r"C:\work\captions.ass")
        self.assertEqual(fg, r"[0:v]setpts=PTS-STARTPTS,ass=filename='C\:\\work\\captions.ass'[v]")
        fg_quote = format_ffmpeg_ass_filtergraph(r"C:\work\O'Neil_captions.ass")
        self.assertEqual(
            fg_quote,
            r"[0:v]setpts=PTS-STARTPTS,ass=filename='C\:\\work\\O'" + "\\" * 3 + r"''Neil_captions.ass'[v]",
        )

        code, out, _ = self.run_main(["ffmpeg-filter", "--ass", r"C:\work\captions.ass", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["escaped_filename"], r"C\:\\work\\captions.ass")

        with self.assertRaises(ValueError):
            escape_ffmpeg_ass_filter("bad\ninjection.ass")
        with self.assertRaises(ValueError):
            escape_ffmpeg_ass_filter("-option.ass")

    def test_ass_builder_sanitizes_carriage_returns_styles_and_nonfinite_times(self) -> None:
        self.assertEqual(escape_ass("line1\r\nline2\r{tag}"), r"line1\Nline2\N\{tag\}")
        with self.assertRaises(ValueError):
            AssStyle(font="Montserrat,0,0\nDialogue: 0,0:00:00.00")
        with self.assertRaises(ValueError):
            AssStyle(font_size=0)
        with self.assertRaises(ValueError):
            ass_time(float("nan"))
        with self.assertRaises(ValueError):
            ass_time(float("inf"))
        with self.assertRaises(ValueError):
            build_ass_document([AssEvent(start=0.0, end=1.0, text="ok")], width=0, height=3840)

    def test_cli_rejects_nonfinite_json_and_invalid_font(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "nan.json"
            bad_json.write_text('{"words": [{"text": "hi", "start": NaN, "end": 1.0}]}', encoding="utf-8")
            code, _, err = self.run_main(["render-ass", "--input", str(bad_json)])
            self.assertEqual(code, 2)
            self.assertIn("Non-finite", err)

        code2, _, err2 = self.run_main(["render-ass", "--font", "Bad,Font", "hello"])
        self.assertEqual(code2, 2)
        self.assertIn("Invalid", err2)

    def test_cli_refuses_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            target = tmp_dir / "real.json"
            target.write_text('{"words": [{"text": "hi", "start": 0.0, "end": 0.5}]}', encoding="utf-8")
            with mock.patch.object(Path, "is_symlink", return_value=True):
                code, _, err = self.run_main(["render-ass", "--input", str(target)])
            self.assertEqual(code, 2)
            self.assertIn("symlink", err.lower())

    def test_default_config_loads(self) -> None:
        config = load_config()
        self.assertIn("profile", config)


def _make_youtube_word_row(
    word: str,
    start: float,
    end: float,
    word_index: int,
    *,
    normalized: str | None = None,
    timing_source: str = "crispasr-token",
    engine: str = "crispasr/parakeet-tdt-0.6b-v3",
    extra: dict | None = None,
) -> dict:
    row = {
        "asr_backend": "parakeet",
        "asr_model": "auto",
        "batch_id": "demo-batch",
        "confidence": 0.985,
        "engine": engine,
        "imported_at": "2026-12-03T12:00:00",
        "item_id": "vid_001",
        "media_path": "clips/vid_001.mp4",
        "normalized": normalized if normalized is not None else word.lower().strip(".,?!"),
        "schema_version": 1,
        "source_url": "https://example.invalid/watch?v=vid_001",
        "speaker": None,
        "start": round(start, 3),
        "end": round(end, 3),
        "timing_source": timing_source,
        "video_id": "vid_001",
        "word": word,
        "word_index": word_index,
    }
    if extra:
        row.update(extra)
    return row


class WordsJsonlIngestionTests(unittest.TestCase):
    def run_main(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_render_ass_ingests_legends_youtube_words_jsonl_fixture(self) -> None:
        rows = [
            _make_youtube_word_row("low", 0.12, 0.38, 0),
            _make_youtube_word_row("raw", 0.38, 0.72, 1),
            _make_youtube_word_row("teaches", 0.72, 1.15, 2),
            _make_youtube_word_row("exacting", 1.20, 1.60, 3),
            _make_youtube_word_row("2.0.", 1.60, 2.00, 4, normalized="2"),
        ]
        jsonl_text = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ledger_path = tmp_dir / "vid_001.words.jsonl"
            ass_path = tmp_dir / "captions.ass"
            manifest_path = tmp_dir / "manifest.json"
            ledger_path.write_text(jsonl_text, encoding="utf-8")

            code, out, err = self.run_main(
                [
                    "render-ass",
                    "--input",
                    str(ledger_path),
                    "--output",
                    str(ass_path),
                    "--manifest-output",
                    str(manifest_path),
                    "--uppercase",
                ]
            )
            self.assertEqual(code, 0, msg=err)
            receipt = json.loads(out)
            self.assertEqual(receipt["status"], "ok")
            self.assertEqual(receipt["caption_text"], "LORA TEACHES EXCITING AS SEEDANCE 2.0.")
            self.assertEqual(receipt["events"], 6)
            self.assertEqual(receipt["decisions"], 2)

            ass_text = ass_path.read_text(encoding="utf-8")
            self.assertIn("Dialogue: 0,0:00:00.12,0:00:00.72,LegendsActive,,0,0,0,,LORA", ass_text)
            self.assertIn("Dialogue: 0,0:00:00.72,0:00:01.15,LegendsActive,,0,0,0,,TEACHES", ass_text)
            self.assertIn("Dialogue: 0,0:00:01.20,0:00:01.40,LegendsActive,,0,0,0,,EXCITING", ass_text)
            self.assertIn("Dialogue: 0,0:00:01.80,0:00:02.00,LegendsActive,,0,0,0,,2.0.", ass_text)

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["normalized_text"], "LoRA teaches exciting as Seedance 2.0.")
            self.assertEqual(manifest["source"], str(ledger_path))

            # Line mode spans first start to final end deterministically
            code_line, out_line, err_line = self.run_main(
                ["render-ass", "--input", str(ledger_path), "--mode", "line", "--uppercase"]
            )
            self.assertEqual(code_line, 0, msg=err_line)
            self.assertIn(
                "Dialogue: 0,0:00:00.12,0:00:02.00,LegendsActive,,0,0,0,,LORA TEACHES EXCITING AS SEEDANCE 2.0.",
                out_line,
            )

    def test_nfa_refined_words_jsonl_preserves_spoken_acronym_timing_and_normalize_handoff(self) -> None:
        nfa_extra = {
            "alignment_ctm": "alignments/nfa/vid_001/output/ctm/words/vid_001.ctm",
            "alignment_engine": "nvidia/nemo-forced-aligner",
            "aligned_at": "2026-12-03T12:05:00",
        }
        rows = [
            _make_youtube_word_row("l", 0.10, 0.25, 0, timing_source="nfa-word-ctm", extra={**nfa_extra, "alignment_word": "l"}),
            _make_youtube_word_row("o", 0.25, 0.40, 1, timing_source="nfa-word-ctm", extra={**nfa_extra, "alignment_word": "o"}),
            _make_youtube_word_row("r", 0.40, 0.55, 2, timing_source="nfa-word-ctm", extra={**nfa_extra, "alignment_word": "r"}),
            _make_youtube_word_row("a.", 0.55, 0.75, 3, timing_source="nfa-word-ctm", extra={**nfa_extra, "alignment_word": "a"}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "acronym.words.jsonl"
            ledger.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            code, out, err = self.run_main(["render-ass", "--input", str(ledger)])
            self.assertEqual(code, 0, msg=err)
            self.assertIn("Dialogue: 0,0:00:00.10,0:00:00.25,LegendsActive,,0,0,0,,L", out)
            self.assertIn("Dialogue: 0,0:00:00.25,0:00:00.40,LegendsActive,,0,0,0,,O", out)
            self.assertIn("Dialogue: 0,0:00:00.40,0:00:00.55,LegendsActive,,0,0,0,,R", out)
            self.assertIn("Dialogue: 0,0:00:00.55,0:00:00.75,LegendsActive,,0,0,0,,A.", out)

            code_norm, out_norm, err_norm = self.run_main(["normalize", "--input", str(ledger), "--manifest"])
            self.assertEqual(code_norm, 0, msg=err_norm)
            manifest = json.loads(out_norm)
            self.assertEqual(manifest["normalized_text"], "L O R A.")
            self.assertEqual(manifest["decisions"][0]["category"], "spoken_acronym_timing")
            self.assertEqual(manifest["source"], str(ledger))

    def test_words_jsonl_skips_blank_lines_and_handles_single_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            multi = Path(tmp) / "blanks.words.jsonl"
            multi.write_text(
                "\n"
                + "   \n"
                + json.dumps(_make_youtube_word_row("low", 0.5, 0.9, 0))
                + "\n\n"
                + json.dumps(_make_youtube_word_row("raw", 0.9, 1.3, 1))
                + "\n   \n",
                encoding="utf-8",
            )
            code, out, err = self.run_main(["render-ass", "--input", str(multi), "--uppercase"])
            self.assertEqual(code, 0, msg=err)
            self.assertIn("Dialogue: 0,0:00:00.50,0:00:01.30,LegendsActive,,0,0,0,,LORA", out)

            single = Path(tmp) / "one.words.jsonl"
            single.write_text(json.dumps(_make_youtube_word_row("hello", 1.0, 1.5, 0)) + "\n", encoding="utf-8")
            code_one, out_one, err_one = self.run_main(["render-ass", "--input", str(single), "--uppercase"])
            self.assertEqual(code_one, 0, msg=err_one)
            self.assertIn("Dialogue: 0,0:00:01.00,0:00:01.50,LegendsActive,,0,0,0,,HELLO", out_one)

    def test_words_jsonl_reports_exact_line_numbers_on_malformed_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Malformed JSON syntax on line 3 (after a blank line on line 2)
            bad_syntax = Path(tmp) / "bad_syntax.words.jsonl"
            bad_syntax.write_text(
                json.dumps(_make_youtube_word_row("ok", 0.0, 0.4, 0)) + "\n\n{not valid json}\n",
                encoding="utf-8",
            )
            code, _, err = self.run_main(["render-ass", "--input", str(bad_syntax)])
            self.assertEqual(code, 2)
            self.assertIn("line 3", err)
            self.assertIn("bad_syntax.words.jsonl", err)

            # Non-object JSON value on line 2
            bad_type = Path(tmp) / "bad_type.words.jsonl"
            bad_type.write_text(
                json.dumps(_make_youtube_word_row("ok", 0.0, 0.4, 0)) + "\n[\"not\", \"an\", \"object\"]\n",
                encoding="utf-8",
            )
            code2, _, err2 = self.run_main(["render-ass", "--input", str(bad_type)])
            self.assertEqual(code2, 2)
            self.assertIn("line 2", err2)
            self.assertIn("expected JSON object", err2)

            # Non-finite NaN on line 2
            bad_nan = Path(tmp) / "bad_nan.words.jsonl"
            bad_nan.write_text(
                json.dumps(_make_youtube_word_row("ok", 0.0, 0.4, 0))
                + '\n{"word": "boom", "start": NaN, "end": 0.9}\n',
                encoding="utf-8",
            )
            code3, _, err3 = self.run_main(["render-ass", "--input", str(bad_nan)])
            self.assertEqual(code3, 2)
            self.assertIn("line 2", err3)
            self.assertIn("Non-finite", err3)

            # Missing word/text/token field on line 2
            missing_word = Path(tmp) / "missing_word.words.jsonl"
            missing_word.write_text(
                json.dumps(_make_youtube_word_row("ok", 0.0, 0.4, 0)) + '\n{"start": 0.4, "end": 0.8}\n',
                encoding="utf-8",
            )
            code4, _, err4 = self.run_main(["render-ass", "--input", str(missing_word)])
            self.assertEqual(code4, 2)
            self.assertIn("line 2", err4)
            self.assertIn("word", err4.lower())

            # Inverted timing (end < start) on line 2
            bad_timing = Path(tmp) / "bad_timing.words.jsonl"
            bad_timing.write_text(
                json.dumps(_make_youtube_word_row("ok", 0.0, 0.4, 0))
                + '\n{"word": "late", "start": 1.2, "end": 0.8}\n',
                encoding="utf-8",
            )
            code5, _, err5 = self.run_main(["render-ass", "--input", str(bad_timing)])
            self.assertEqual(code5, 2)
            self.assertIn("line 2", err5)
            self.assertIn("precedes", err5)

            # Empty JSONL file
            empty = Path(tmp) / "empty.words.jsonl"
            empty.write_text("\n   \n", encoding="utf-8")
            code6, _, err6 = self.run_main(["render-ass", "--input", str(empty)])
            self.assertEqual(code6, 2)
            self.assertIn("no JSON objects", err6)

            # Negative timestamp on line 1 formats cleanly without a stray period before location
            neg_ts = Path(tmp) / "negative_ts.words.jsonl"
            neg_ts.write_text('{"word": "neg", "start": -0.5, "end": 0.5}\n', encoding="utf-8")
            code7, _, err7 = self.run_main(["render-ass", "--input", str(neg_ts)])
            self.assertEqual(code7, 2)
            self.assertIn("expected 0.0 <= start <= 86400.0 in negative_ts.words.jsonl at line 1", err7)
            self.assertNotIn(". in ", err7)

            # Non-numeric timestamp on line 2 also strips trailing period before location
            bad_ts = Path(tmp) / "bad_ts.words.jsonl"
            bad_ts.write_text(
                json.dumps(_make_youtube_word_row("ok", 0.0, 0.4, 0))
                + '\n{"word": "oops", "start": 0.4, "end": "not-a-number"}\n',
                encoding="utf-8",
            )
            code8, _, err8 = self.run_main(["render-ass", "--input", str(bad_ts)])
            self.assertEqual(code8, 2)
            self.assertIn("expected finite number in bad_ts.words.jsonl at line 2", err8)
            self.assertNotIn(". in ", err8)

    def test_words_jsonl_enforces_strict_utf8_size_cap_and_symlink_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # Invalid UTF-8 bytes rejected strictly
            bad_utf8 = tmp_dir / "bad_utf8.words.jsonl"
            bad_utf8.write_bytes(b'{"word": "hi", "start": 0.0, "end": 0.5}\n\xff\xfe\x00')
            code, _, err = self.run_main(["render-ass", "--input", str(bad_utf8)])
            self.assertEqual(code, 2)
            self.assertIn("utf-8", err.lower())

            # Oversized JSONL rejected cleanly under MAX_INPUT_BYTES
            oversized = tmp_dir / "oversized.words.jsonl"
            oversized.write_text(
                "".join(json.dumps(_make_youtube_word_row("word", i * 0.2, (i + 1) * 0.2, i)) + "\n" for i in range(10)),
                encoding="utf-8",
            )
            with mock.patch("legends_captions.cli.MAX_INPUT_BYTES", 64):
                code_big, _, err_big = self.run_main(["render-ass", "--input", str(oversized)])
            self.assertEqual(code_big, 2)
            self.assertIn("maximum size", err_big.lower())

            # Symlink refusal on *.words.jsonl (direct file symlink)
            with mock.patch.object(Path, "is_symlink", return_value=True):
                code_sym, _, err_sym = self.run_main(["render-ass", "--input", str(oversized)])
            self.assertEqual(code_sym, 2)
            self.assertIn("symlink", err_sym.lower())

            # Symlink refusal on parent directory
            real_is_symlink = Path.is_symlink

            def fake_parent_symlink(self_path: Path) -> bool:
                if self_path == tmp_dir:
                    return True
                return real_is_symlink(self_path)

            with mock.patch.object(Path, "is_symlink", fake_parent_symlink):
                code_psym, _, err_psym = self.run_main(["render-ass", "--input", str(oversized)])
            self.assertEqual(code_psym, 2)
            self.assertIn("symlink", err_psym.lower())

    def test_junction_detection_python311_fallback_and_cross_platform_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fake_junc = tmp_dir / "junc_dir"
            fake_junc.mkdir()
            ledger = fake_junc / "clip.words.jsonl"
            ledger.write_text(json.dumps(_make_youtube_word_row("ok", 0.0, 0.4, 0)) + "\n", encoding="utf-8")
            ass_file = fake_junc / "captions.ass"
            ass_file.write_text("[Script Info]\n", encoding="utf-8")

            # 1) Python 3.12+ os.path.isjunction path
            def fake_isjunction(candidate) -> bool:
                return Path(candidate) == fake_junc

            with mock.patch("legends_captions.cli.os.path.isjunction", fake_isjunction, create=True):
                self.assertTrue(_is_symlink_or_junction(fake_junc))
                self.assertFalse(_is_symlink_or_junction(tmp_dir))

                code_in, _, err_in = self.run_main(["normalize", "--input", str(ledger)])
                self.assertEqual(code_in, 2)
                self.assertIn("junction", err_in.lower())

                code_out, _, err_out = self.run_main(
                    ["render-ass", "--output", str(fake_junc / "out.ass"), "--overwrite", "hello"]
                )
                self.assertEqual(code_out, 2)
                self.assertIn("junction", err_out.lower())

                code_man, _, err_man = self.run_main(
                    [
                        "render-ass",
                        "--output",
                        str(tmp_dir / "safe.ass"),
                        "--manifest-output",
                        str(fake_junc / "manifest.json"),
                        "--overwrite",
                        "hello",
                    ]
                )
                self.assertEqual(code_man, 2)
                self.assertIn("junction", err_man.lower())
                self.assertFalse((tmp_dir / "safe.ass").exists())

                code_ass, _, err_ass = self.run_main(["ffmpeg-filter", "--ass", str(ass_file)])
                self.assertEqual(code_ass, 2)
                self.assertIn("junction", err_ass.lower())

            # 2) Python 3.11 fallback (os.path.isjunction absent -> os.lstat reparse tag & attribute checks)
            real_lstat = os.lstat
            for fake_st, expected in (
                (SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0xA0000003, st_file_attributes=0x0410), True),
                (SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0xA000000C, st_file_attributes=0x0410), True),
                (SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0, st_file_attributes=0x0410), True),
                (SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0x9000001A, st_file_attributes=0x0410), False),
                (SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0, st_file_attributes=0x0010), False),
            ):
                def fake_lstat(candidate, _st=fake_st):
                    if Path(candidate) == fake_junc:
                        return _st
                    return real_lstat(candidate)

                with mock.patch("legends_captions.cli.os.path.isjunction", None, create=True), mock.patch(
                    "legends_captions.cli.os.lstat", side_effect=fake_lstat
                ):
                    self.assertEqual(_is_symlink_or_junction(fake_junc), expected)

            # Verify full CLI refusal on Python 3.11 fallback when parent has IO_REPARSE_TAG_MOUNT_POINT
            def fake_lstat_mount(candidate):
                if Path(candidate) == fake_junc:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0xA0000003, st_file_attributes=0x0410)
                return real_lstat(candidate)

            with mock.patch("legends_captions.cli.os.path.isjunction", None, create=True), mock.patch(
                "legends_captions.cli.os.lstat", side_effect=fake_lstat_mount
            ):
                code_311_in, _, err_311_in = self.run_main(["render-ass", "--input", str(ledger)])
                self.assertEqual(code_311_in, 2)
                self.assertIn("junction", err_311_in.lower())

                code_311_ass, _, err_311_ass = self.run_main(["ffmpeg-filter", "--ass", str(ass_file)])
                self.assertEqual(code_311_ass, 2)
                self.assertIn("junction", err_311_ass.lower())

            # Non-existent path never triggers false positive
            self.assertFalse(_is_symlink_or_junction(tmp_dir / "does_not_exist.ass"))

    @unittest.skipUnless(sys.platform == "win32", "Windows NTFS directory junction regression test")
    def test_windows_real_ntfs_junction_blocked_across_cli_and_helpers(self) -> None:
        import _winapi

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            real_target = tmp_dir / "real_target"
            real_target.mkdir()
            safe_out = tmp_dir / "safe_out"
            safe_out.mkdir()
            ledger = real_target / "nested.words.jsonl"
            ledger.write_text(json.dumps(_make_youtube_word_row("junction", 0.0, 0.5, 0)) + "\n", encoding="utf-8")
            ass_target = real_target / "existing.ass"
            ass_target.write_text("[Script Info]\n", encoding="utf-8")
            cfg_target = real_target / "cfg.json"
            cfg_target.write_text('{"profile": "test"}\n', encoding="utf-8")

            junc_dir = tmp_dir / "junc_link"
            _winapi.CreateJunction(str(real_target), str(junc_dir))
            try:
                self.assertTrue(_is_symlink_or_junction(junc_dir))
                self.assertFalse(_is_symlink_or_junction(real_target))

                # Also prove Python 3.11 lstat fallback detects the real NTFS junction
                with mock.patch("legends_captions.cli.os.path.isjunction", None, create=True):
                    self.assertTrue(_is_symlink_or_junction(junc_dir))

                # --input traversal on normalize and render-ass
                code_norm, _, err_norm = self.run_main(["normalize", "--input", str(junc_dir / "nested.words.jsonl")])
                self.assertEqual(code_norm, 2)
                self.assertIn("junction", err_norm.lower())

                code_render_in, _, err_render_in = self.run_main(
                    ["render-ass", "--input", str(junc_dir / "nested.words.jsonl")]
                )
                self.assertEqual(code_render_in, 2)
                self.assertIn("junction", err_render_in.lower())

                # Direct junction path passed as --input
                code_direct_in, _, err_direct_in = self.run_main(["normalize", "--input", str(junc_dir)])
                self.assertEqual(code_direct_in, 2)
                self.assertIn("junction", err_direct_in.lower())

                # Traversal with '..' crossing a junction
                sibling_ledger = tmp_dir / "sibling.words.jsonl"
                sibling_ledger.write_text(json.dumps(_make_youtube_word_row("ok", 0.0, 0.5, 0)) + "\n", encoding="utf-8")
                dotdot_path = junc_dir / ".." / "sibling.words.jsonl"
                code_dotdot, _, err_dotdot = self.run_main(["normalize", "--input", str(dotdot_path)])
                self.assertEqual(code_dotdot, 2)
                self.assertIn("junction", err_dotdot.lower())

                # --output traversal on render-ass (zero files created in real_target)
                code_out, _, err_out = self.run_main(
                    [
                        "render-ass",
                        "--input",
                        str(ledger),
                        "--output",
                        str(junc_dir / "out_via_junction.ass"),
                        "--overwrite",
                    ]
                )
                self.assertEqual(code_out, 2)
                self.assertIn("junction", err_out.lower())
                self.assertFalse((real_target / "out_via_junction.ass").exists())

                # --manifest-output traversal on render-ass fails atomically before writing --output
                code_man, _, err_man = self.run_main(
                    [
                        "render-ass",
                        "--input",
                        str(ledger),
                        "--output",
                        str(safe_out / "atomic.ass"),
                        "--manifest-output",
                        str(junc_dir / "manifest.json"),
                        "--overwrite",
                    ]
                )
                self.assertEqual(code_man, 2)
                self.assertIn("junction", err_man.lower())
                self.assertFalse((safe_out / "atomic.ass").exists())
                self.assertFalse((real_target / "manifest.json").exists())

                # --ass traversal and direct junction target on ffmpeg-filter
                code_ass, _, err_ass = self.run_main(["ffmpeg-filter", "--ass", str(junc_dir / "existing.ass")])
                self.assertEqual(code_ass, 2)
                self.assertIn("junction", err_ass.lower())

                code_ass_dir, _, err_ass_dir = self.run_main(["ffmpeg-filter", "--ass", str(junc_dir)])
                self.assertEqual(code_ass_dir, 2)
                self.assertIn("junction", err_ass_dir.lower())

                # --config traversal on doctor
                code_cfg, _, err_cfg = self.run_main(["doctor", "--config", str(junc_dir / "cfg.json")])
                self.assertEqual(code_cfg, 2)
                self.assertIn("junction", err_cfg.lower())

                # Direct helper guards
                with self.assertRaises(ValueError):
                    _read_safe_text_file(junc_dir / "nested.words.jsonl", max_bytes=1024, label="test input")
                with self.assertRaises(ValueError):
                    _write_safe_file(junc_dir / "direct.ass", "blocked\n", overwrite=True, label="test output")
                self.assertFalse((real_target / "direct.ass").exists())
            finally:
                if junc_dir.exists() or _is_symlink_or_junction(junc_dir):
                    os.rmdir(junc_dir)

    def test_tokens_from_json_payload_handles_jsonl_string_and_second_aliases(self) -> None:
        raw_jsonl = (
            '{"word": "hello", "start_seconds": 0.25, "end_seconds": 0.75}\n'
            '{"token": "world", "start_seconds": 0.75, "end_seconds": 1.25}\n'
        )
        tokens = _tokens_from_json_payload(raw_jsonl)
        self.assertEqual([(t.text, t.start, t.end) for t in tokens], [("hello", 0.25, 0.75), ("world", 0.75, 1.25)])

        # Multi-line JSONL saved under .json extension is also accepted
        with tempfile.TemporaryDirectory() as tmp:
            poly = Path(tmp) / "ledger.json"
            poly.write_text(raw_jsonl, encoding="utf-8")
            code, out, err = self.run_main(["normalize", "--input", str(poly), "--uppercase"])
            self.assertEqual(code, 0, msg=err)
            self.assertEqual(out.strip(), "HELLO WORLD")

            # Passing both positional text and --input fails closed
            code_both, _, err_both = self.run_main(["render-ass", "--input", str(poly), "extra"])
            self.assertEqual(code_both, 2)
            self.assertIn("not both", err_both)


class DoctorFfmpegProbeTests(unittest.TestCase):
    def run_main(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_version_and_filter_parsers(self) -> None:
        ver, raw = _parse_tool_version("ffmpeg version 8.1.4 Copyright (c) 2000-2026 the FFmpeg developers\n")
        self.assertEqual(ver, "8.1.4")
        self.assertIsNone(_ffmpeg_version_advisory(ver, raw))

        ver_snap_old, raw_snap_old = _parse_tool_version(
            "ffmpeg version 2022-09-26-git-dd2ea014ef-full_build-www.gyan.dev Copyright (c) 2000-2022 the FFmpeg developers\n"
        )
        self.assertEqual(ver_snap_old, "2022-09-26-git-dd2ea014ef-full_build-www.gyan.dev")
        self.assertIn("pre-2024", _ffmpeg_version_advisory(ver_snap_old, raw_snap_old) or "")

        self.assertIsNone(_ffmpeg_version_advisory("2025-05-01-git-1234567890-full_build-www.gyan.dev"))
        self.assertIn("older than 6.0", _ffmpeg_version_advisory("5.1.6") or "")
        self.assertIn("older than 6.0", _ffmpeg_version_advisory("n5.1.2-3-gabcdef") or "")
        self.assertIsNone(_ffmpeg_version_advisory("6.0"))
        self.assertIsNone(_ffmpeg_version_advisory("n7.1.1"))
        self.assertIn("pre-2024", _ffmpeg_version_advisory("N-108000-gabcdef-20230501") or "")
        self.assertIsNone(_ffmpeg_version_advisory("N-117000-gabcdef-20241101"))
        self.assertIn(
            "pre-2024",
            _ffmpeg_version_advisory(
                "N-108000-gabcdef",
                "ffmpeg version N-108000-gabcdef Copyright (c) 2000-2022 the FFmpeg developers",
            )
            or "",
        )

        filters = _parse_ffmpeg_filters(
            "Filters:\n"
            "  T.. = Timeline support\n"
            "  .S. = Slice threading\n"
            " ... ass               V->V       Render ASS subtitles onto input video using the libass library.\n"
            " ... subtitles         V->V       Render text subtitles onto input video using the libass library.\n"
            " T.. scale             V->V       Scale the input video size.\n"
        )
        self.assertEqual(filters, {"ass", "subtitles", "scale"})

    def test_doctor_reports_modern_ffmpeg_and_libass_filters_without_shell(self) -> None:
        calls: list[tuple[list[str], dict]] = []

        def fake_which(name: str) -> str | None:
            return f"/usr/bin/{name}"

        def fake_run(argv, **kwargs):
            calls.append((list(argv), dict(kwargs)))
            if argv[0].endswith("ffmpeg") and "-version" in argv:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="ffmpeg version 8.1.4 Copyright (c) 2000-2026 the FFmpeg developers\n", stderr=""
                )
            if argv[0].endswith("ffmpeg") and "-filters" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=(
                        " ... ass               V->V       Render ASS subtitles onto input video using the libass library.\n"
                        " ... subtitles         V->V       Render text subtitles onto input video using the libass library.\n"
                    ),
                    stderr="",
                )
            if argv[0].endswith("ffprobe") and "-version" in argv:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="ffprobe version 8.1.4 Copyright (c) 2000-2026 the FFmpeg developers\n", stderr=""
                )
            raise AssertionError(f"Unexpected probe command: {argv}")

        with mock.patch("legends_captions.cli.shutil.which", side_effect=fake_which), mock.patch(
            "legends_captions.cli.subprocess.run", side_effect=fake_run
        ):
            code, out, err = self.run_main(["doctor"])

        self.assertEqual(code, 0, msg=err)
        report = json.loads(out)
        self.assertEqual(report["version"], __version__)
        self.assertEqual(report["ffmpeg"], "/usr/bin/ffmpeg")
        self.assertEqual(report["ffmpeg_version"], "8.1.4")
        self.assertEqual(report["ffprobe"], "/usr/bin/ffprobe")
        self.assertEqual(report["ffprobe_version"], "8.1.4")
        self.assertTrue(report["ass_filter_available"])
        self.assertTrue(report["subtitles_filter_available"])
        self.assertEqual(report["advisories"], [])
        self.assertEqual(len(calls), 3)
        for argv, kwargs in calls:
            self.assertIsInstance(argv, list)
            self.assertFalse(kwargs.get("shell", False))
            self.assertGreater(kwargs.get("timeout", 0), 0)

    def test_doctor_flags_pre_2024_snapshot_and_missing_libass_as_advisories(self) -> None:
        def fake_which(name: str) -> str | None:
            return f"/opt/bin/{name}"

        def fake_run(argv, **kwargs):
            if argv[0].endswith("ffmpeg") and "-version" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout="ffmpeg version 2022-09-26-git-dd2ea014ef-full_build-www.gyan.dev Copyright (c) 2000-2022\n",
                    stderr="",
                )
            if argv[0].endswith("ffmpeg") and "-filters" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=" T.. scale             V->V       Scale the input video size.\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout="ffprobe version 2022-09-26-git-dd2ea014ef-full_build-www.gyan.dev Copyright (c) 2007-2022\n",
                stderr="",
            )

        with mock.patch("legends_captions.cli.shutil.which", side_effect=fake_which), mock.patch(
            "legends_captions.cli.subprocess.run", side_effect=fake_run
        ):
            code, out, _ = self.run_main(["doctor"])

        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["ffmpeg_version"], "2022-09-26-git-dd2ea014ef-full_build-www.gyan.dev")
        self.assertEqual(report["ffprobe_version"], "2022-09-26-git-dd2ea014ef-full_build-www.gyan.dev")
        self.assertFalse(report["ass_filter_available"])
        self.assertFalse(report["subtitles_filter_available"])
        self.assertTrue(any("pre-2024" in note for note in report["advisories"]))
        self.assertTrue(any("libass" in note for note in report["advisories"]))

    def test_doctor_handles_missing_binaries_and_probe_timeout_gracefully(self) -> None:
        with mock.patch("legends_captions.cli.shutil.which", return_value=None):
            code, out, _ = self.run_main(["doctor"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertIsNone(report["ffmpeg"])
        self.assertIsNone(report["ffmpeg_version"])
        self.assertIsNone(report["ffprobe"])
        self.assertIsNone(report["ffprobe_version"])
        self.assertFalse(report["ass_filter_available"])
        self.assertFalse(report["subtitles_filter_available"])
        self.assertGreaterEqual(len(report["advisories"]), 2)

        def fake_timeout(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout", 10))

        with mock.patch("legends_captions.cli.shutil.which", return_value="/usr/bin/ffmpeg"), mock.patch(
            "legends_captions.cli.subprocess.run", side_effect=fake_timeout
        ):
            code_to, out_to, _ = self.run_main(["doctor"])
        self.assertEqual(code_to, 0)
        report_to = json.loads(out_to)
        self.assertIsNone(report_to["ffmpeg_version"])
        self.assertFalse(report_to["ass_filter_available"])
        self.assertTrue(any("timed out" in note for note in report_to["advisories"]))


class RoutesCatalogContractTests(unittest.TestCase):
    def test_routes_json_matches_cli_subcommands_and_version(self) -> None:
        routes_path = Path(__file__).resolve().parents[1] / "routes.json"
        self.assertTrue(routes_path.is_file())
        data = json.loads(routes_path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "legends.routes/v1")
        self.assertEqual(data["module"], "legends-captions")
        self.assertEqual(data["version"], __version__)

        parser = build_parser()
        subparsers_action = next(
            action for action in parser._actions if getattr(action, "choices", None) is not None
        )
        cli_commands = sorted(subparsers_action.choices.keys())
        route_commands = sorted(route["command"] for route in data["routes"])
        self.assertEqual(route_commands, cli_commands)


if __name__ == "__main__":
    unittest.main()
