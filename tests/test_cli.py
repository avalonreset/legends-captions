"""Smoke and security regression tests proving the installed CLI entry points work end to end."""
import contextlib
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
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
    MAX_CAPTION_TOKENS,
    MAX_PROBE_STREAM_BYTES,
    _configure_utf8_stdio,
    _drain_stream_bounded,
    _ffmpeg_version_advisory,
    _is_symlink_or_junction,
    _parse_ffmpeg_filters,
    _parse_tool_version,
    _probe_tool_command,
    _read_safe_text_file,
    _resolve_external_binary,
    _resolve_render_policy,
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
        self.assertEqual(escape_ass(r"50\50"), r"50\50")
        self.assertEqual(escape_ass(r"C:\New\node\home"), "C:\\\u2060New\\\u2060node\\\u2060home")
        self.assertEqual(escape_ass("C:\\New\nnext"), "C:\\\u2060New\\Nnext")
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
            self.assertIn("Dialogue: 0,0:00:01.20,0:00:01.33,LegendsActive,,0,0,0,,EXCITING", ass_text)
            self.assertIn("Dialogue: 0,0:00:01.33,0:00:01.47,LegendsActive,,0,0,0,,AS", ass_text)
            self.assertIn("Dialogue: 0,0:00:01.47,0:00:01.60,LegendsActive,,0,0,0,,SEEDANCE", ass_text)
            self.assertIn("Dialogue: 0,0:00:01.60,0:00:02.00,LegendsActive,,0,0,0,,2.0.", ass_text)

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


class _FakePopen:
    def __init__(
        self,
        argv,
        *,
        returncode: int = 0,
        stdout: bytes = b"",
        stderr: bytes = b"",
        timeout_on_wait: bool = False,
    ) -> None:
        self.argv = argv
        self.returncode = returncode
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self._timeout_on_wait = timeout_on_wait
        self.wait_timeouts: list[object] = []
        self.killed = False

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self._timeout_on_wait and not self.killed:
            raise subprocess.TimeoutExpired(self.argv, timeout or 10)
        return self.returncode

    def kill(self) -> None:
        self.killed = True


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
        # Semver must take precedence over embedded snapshot dates
        self.assertIsNone(_ffmpeg_version_advisory("n6.1-20231115-gabcdef"))
        self.assertIn("older than 6.0", _ffmpeg_version_advisory("4.4.5-20240801") or "")
        self.assertIn("older than 6.0", _ffmpeg_version_advisory("7:5.1.6-0+deb12u1") or "")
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
        calls: list[tuple[list[str], dict, _FakePopen]] = []

        def fake_resolve(name: str) -> str | None:
            return f"/usr/bin/{name}"

        def fake_popen(argv, **kwargs):
            if argv[0].endswith("ffmpeg") and "-version" in argv:
                proc = _FakePopen(
                    argv,
                    stdout=b"ffmpeg version 8.1.4 Copyright (c) 2000-2026 the FFmpeg developers\n",
                )
            elif argv[0].endswith("ffmpeg") and "-filters" in argv:
                proc = _FakePopen(
                    argv,
                    stdout=(
                        b" ... ass               V->V       Render ASS subtitles onto input video using the libass library.\n"
                        b" ... subtitles         V->V       Render text subtitles onto input video using the libass library.\n"
                    ),
                )
            elif argv[0].endswith("ffprobe") and "-version" in argv:
                proc = _FakePopen(
                    argv,
                    stdout=b"ffprobe version 8.1.4 Copyright (c) 2000-2026 the FFmpeg developers\n",
                )
            else:
                raise AssertionError(f"Unexpected probe command: {argv}")
            calls.append((list(argv), dict(kwargs), proc))
            return proc

        with mock.patch("legends_captions.cli._resolve_external_binary", side_effect=fake_resolve), mock.patch(
            "legends_captions.cli.subprocess.Popen", side_effect=fake_popen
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
        for argv, kwargs, proc in calls:
            self.assertIsInstance(argv, list)
            self.assertFalse(kwargs.get("shell", False))
            self.assertEqual(kwargs.get("stdin"), subprocess.DEVNULL)
            self.assertGreater(proc.wait_timeouts[0], 0)

    def test_doctor_flags_pre_2024_snapshot_and_missing_libass_as_advisories(self) -> None:
        def fake_resolve(name: str) -> str | None:
            return f"/opt/bin/{name}"

        def fake_popen(argv, **kwargs):
            if argv[0].endswith("ffmpeg") and "-version" in argv:
                return _FakePopen(
                    argv,
                    stdout=b"ffmpeg version 2022-09-26-git-dd2ea014ef-full_build-www.gyan.dev Copyright (c) 2000-2022\n",
                )
            if argv[0].endswith("ffmpeg") and "-filters" in argv:
                return _FakePopen(
                    argv,
                    stdout=b" T.. scale             V->V       Scale the input video size.\n",
                )
            return _FakePopen(
                argv,
                stdout=b"ffprobe version 2022-09-26-git-dd2ea014ef-full_build-www.gyan.dev Copyright (c) 2007-2022\n",
            )

        with mock.patch("legends_captions.cli._resolve_external_binary", side_effect=fake_resolve), mock.patch(
            "legends_captions.cli.subprocess.Popen", side_effect=fake_popen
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
        with mock.patch("legends_captions.cli._resolve_external_binary", return_value=None):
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

        procs: list[_FakePopen] = []

        def fake_timeout_popen(argv, **kwargs):
            proc = _FakePopen(argv, timeout_on_wait=True)
            procs.append(proc)
            return proc

        with mock.patch("legends_captions.cli._resolve_external_binary", return_value="/usr/bin/ffmpeg"), mock.patch(
            "legends_captions.cli.subprocess.Popen", side_effect=fake_timeout_popen
        ):
            code_to, out_to, _ = self.run_main(["doctor"])
        self.assertEqual(code_to, 0)
        report_to = json.loads(out_to)
        self.assertIsNone(report_to["ffmpeg_version"])
        self.assertFalse(report_to["ass_filter_available"])
        self.assertTrue(any("timed out" in note for note in report_to["advisories"]))
        self.assertTrue(all(p.killed for p in procs))

    def test_probe_tool_command_bounds_stdout_and_stderr_streams(self) -> None:
        script = (
            "import sys; "
            "sys.stdout.buffer.write(b'A' * (1024 * 1024 + 250000)); "
            "sys.stderr.buffer.write(b'B' * (1024 * 1024 + 250000))"
        )
        ok, combined, err = _probe_tool_command([sys.executable, "-c", script], timeout=15)
        self.assertTrue(ok, msg=err)
        self.assertIsNone(err)
        self.assertEqual(combined.count("A"), MAX_PROBE_STREAM_BYTES)
        self.assertEqual(combined.count("B"), MAX_PROBE_STREAM_BYTES)
        self.assertLessEqual(len(combined), 2 * MAX_PROBE_STREAM_BYTES + 1)

    def test_drain_stream_bounded_prefers_read1_and_ignores_close_valueerror(self) -> None:
        class _Read1Stream:
            def __init__(self) -> None:
                self.chunks = [b"hello", b"world", b""]
                self.read1_calls = 0
                self.closed = False

            def read1(self, _size: int) -> bytes:
                self.read1_calls += 1
                return self.chunks.pop(0)

            def read(self, _size: int) -> bytes:
                raise AssertionError("Expected read1 to be preferred over read")

            def close(self) -> None:
                self.closed = True
                raise ValueError("already closed")

        sink1: list[bytes] = []
        stream1 = _Read1Stream()
        _drain_stream_bounded(stream1, 7, sink1)
        self.assertEqual(b"".join(sink1), b"hellowo")
        self.assertGreaterEqual(stream1.read1_calls, 2)
        self.assertTrue(stream1.closed)

        class _ReadOnlyStream:
            def __init__(self) -> None:
                self.chunks = [b"abc", b""]
                self.closed = False

            def read(self, _size: int) -> bytes:
                return self.chunks.pop(0)

            def close(self) -> None:
                self.closed = True

        sink2: list[bytes] = []
        stream2 = _ReadOnlyStream()
        _drain_stream_bounded(stream2, 10, sink2)
        self.assertEqual(b"".join(sink2), b"abc")
        self.assertTrue(stream2.closed)

    def test_resolve_external_binary_allows_package_manager_links_and_blocks_cwd_and_shims(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cwd_dir = tmp_dir / "untrusted_cwd"
            shim_dir = tmp_dir / "shim_bin"
            safe_dir = tmp_dir / "safe_bin"
            pkg_dir = tmp_dir / "pkg_cellar_bin"
            cwd_dir.mkdir()
            shim_dir.mkdir()
            safe_dir.mkdir()
            pkg_dir.mkdir()

            # Plant local CWD decoys (.cmd, .bat, .vbs, .ps1, .exe, and POSIX binary)
            for decoy in ("ffmpeg.cmd", "ffmpeg.bat", "ffmpeg.vbs", "ffmpeg.ps1", "ffmpeg.exe", "ffmpeg"):
                p = cwd_dir / decoy
                p.write_text("rem decoy\n", encoding="utf-8")
                if sys.platform != "win32":
                    os.chmod(p, 0o755)

            # Plant script shims on PATH (must NEVER be matched on Windows)
            for shim in ("ffmpeg.cmd", "ffmpeg.bat", "ffmpeg.vbs", "ffmpeg.ps1"):
                (shim_dir / shim).write_text("rem shim\n", encoding="utf-8")

            # Plant real-looking binaries in safe_dir and pkg_dir
            real_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
            safe_bin = safe_dir / real_name
            safe_bin.write_bytes(b"MZ" if sys.platform == "win32" else b"#!/bin/sh\n")
            pkg_bin = pkg_dir / real_name
            pkg_bin.write_bytes(b"MZ" if sys.platform == "win32" else b"#!/bin/sh\n")
            if sys.platform != "win32":
                os.chmod(safe_bin, 0o755)
                os.chmod(pkg_bin, 0o755)

            expected_safe_bin = str(safe_bin.resolve())
            expected_pkg_bin = str(pkg_bin.resolve())

            orig_cwd = os.getcwd()
            os.chdir(cwd_dir)
            try:
                # 1) Empty, '.', '..', relative path, explicit CWD, and shim-only PATH resolve to None
                untrusted_path = os.pathsep.join(["", ".", "..", "relative_bin", str(cwd_dir), str(shim_dir)])
                with mock.patch.dict(os.environ, {"PATH": untrusted_path}):
                    if sys.platform == "win32":
                        self.assertIsNone(_resolve_external_binary("ffmpeg"))
                    else:
                        with mock.patch.dict(
                            os.environ, {"PATH": os.pathsep.join(["", ".", "..", "relative_bin", str(shim_dir)])}
                        ):
                            self.assertIsNone(_resolve_external_binary("ffmpeg"))

                # 1b) NUL bytes in PATH entry or binary name are skipped safely
                with mock.patch("legends_captions.cli.os.environ", {"PATH": f"C:\\bad\x00dir{os.pathsep}{safe_dir}"}):
                    self.assertEqual(_resolve_external_binary("ffmpeg"), expected_safe_bin)
                self.assertIsNone(_resolve_external_binary("bad\x00name"))

                # 2) Valid safe_dir resolves to canonical safe_bin and ignores earlier CWD/shim entries
                mixed_path = os.pathsep.join(["", ".", str(cwd_dir), str(shim_dir), str(safe_dir)])
                with mock.patch.dict(os.environ, {"PATH": mixed_path}):
                    if sys.platform == "win32":
                        self.assertEqual(_resolve_external_binary("ffmpeg"), expected_safe_bin)
                    else:
                        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", str(shim_dir), str(safe_dir)])}):
                            self.assertEqual(_resolve_external_binary("ffmpeg"), expected_safe_bin)

                # 3) Package-manager symlink binary resolving to safe pkg_bin SUCCEEDS (Homebrew/WinGet/Nix)
                real_resolve = Path.resolve

                def fake_resolve_to_pkg(self_path: Path, strict: bool = False) -> Path:
                    if self_path == safe_bin:
                        return Path(expected_pkg_bin)
                    return real_resolve(self_path, strict=strict)

                with mock.patch.dict(os.environ, {"PATH": str(safe_dir)}), mock.patch.object(
                    Path, "resolve", fake_resolve_to_pkg
                ):
                    self.assertEqual(_resolve_external_binary("ffmpeg"), expected_pkg_bin)

                # 3b) Simulated POSIX Homebrew symlink enforces os.access(..., X_OK)
                posix_bin = safe_dir / "ffmpeg"
                posix_bin.write_bytes(b"#!/bin/sh\n")
                expected_posix_pkg = str((pkg_dir / "ffmpeg").resolve())
                (pkg_dir / "ffmpeg").write_bytes(b"#!/bin/sh\n")

                def fake_resolve_posix_brew(self_path: Path, strict: bool = False) -> Path:
                    if self_path == posix_bin:
                        return Path(expected_posix_pkg)
                    return real_resolve(self_path, strict=strict)

                with mock.patch("legends_captions.cli.sys.platform", "darwin"), mock.patch.dict(
                    os.environ, {"PATH": str(safe_dir)}
                ), mock.patch.object(Path, "resolve", fake_resolve_posix_brew):
                    with mock.patch("legends_captions.cli.os.access", return_value=True):
                        self.assertEqual(_resolve_external_binary("ffmpeg"), expected_posix_pkg)
                    with mock.patch("legends_captions.cli.os.access", return_value=False):
                        self.assertIsNone(_resolve_external_binary("ffmpeg"))

                # 4) Symlink binary resolving into CWD or to a .cmd/.bat shim is REJECTED on Windows
                if sys.platform == "win32":
                    cwd_bin_resolved = (cwd_dir / "ffmpeg.exe").resolve()
                    shim_cmd_resolved = (shim_dir / "ffmpeg.cmd").resolve()

                    def fake_resolve_to_cwd(self_path: Path, strict: bool = False) -> Path:
                        if self_path == safe_bin:
                            return cwd_bin_resolved
                        return real_resolve(self_path, strict=strict)

                    def fake_resolve_to_shim(self_path: Path, strict: bool = False) -> Path:
                        if self_path == safe_bin:
                            return shim_cmd_resolved
                        return real_resolve(self_path, strict=strict)

                    with mock.patch.dict(os.environ, {"PATH": str(safe_dir)}), mock.patch.object(
                        Path, "resolve", fake_resolve_to_cwd
                    ):
                        self.assertIsNone(_resolve_external_binary("ffmpeg"))

                    with mock.patch.dict(os.environ, {"PATH": str(safe_dir)}), mock.patch.object(
                        Path, "resolve", fake_resolve_to_shim
                    ):
                        self.assertIsNone(_resolve_external_binary("ffmpeg"))

                # 5) Broken/looping symlink candidate is skipped, whereas non-symlink AppExecLink stub falls back cleanly
                def fake_resolve_broken(self_path: Path, strict: bool = False) -> Path:
                    if self_path == safe_bin:
                        raise OSError(1920, "The file cannot be accessed by the system")
                    return real_resolve(self_path, strict=strict)

                with mock.patch.dict(os.environ, {"PATH": str(safe_dir)}), mock.patch.object(
                    Path, "resolve", fake_resolve_broken
                ), mock.patch("legends_captions.cli._is_symlink_or_junction", return_value=True):
                    self.assertIsNone(_resolve_external_binary("ffmpeg"))

                with mock.patch.dict(os.environ, {"PATH": str(safe_dir)}), mock.patch.object(
                    Path, "resolve", fake_resolve_broken
                ), mock.patch("legends_captions.cli._is_symlink_or_junction", return_value=False):
                    self.assertEqual(_resolve_external_binary("ffmpeg"), expected_safe_bin)

                # 6) Real Windows NTFS junction dirs on PATH: Scoop-style junction to safe_dir SUCCEEDS,
                #    while junction pointing to CWD is REJECTED
                if sys.platform == "win32":
                    import _winapi

                    junc_safe = tmp_dir / "scoop_current_bin"
                    junc_cwd = tmp_dir / "junc_to_cwd"
                    _winapi.CreateJunction(str(safe_dir), str(junc_safe))
                    _winapi.CreateJunction(str(cwd_dir), str(junc_cwd))
                    try:
                        with mock.patch.dict(os.environ, {"PATH": str(junc_safe)}):
                            self.assertEqual(_resolve_external_binary("ffmpeg"), expected_safe_bin)
                        with mock.patch.dict(os.environ, {"PATH": str(junc_cwd)}):
                            self.assertIsNone(_resolve_external_binary("ffmpeg"))
                    finally:
                        for junc in (junc_safe, junc_cwd):
                            if junc.exists() or _is_symlink_or_junction(junc):
                                os.rmdir(junc)

                # 7) Real file symlinks when permitted by the OS (POSIX always; Windows with Developer Mode)
                link_dir = tmp_dir / "real_links"
                link_dir.mkdir()
                safe_link = link_dir / real_name
                try:
                    os.symlink(pkg_bin, safe_link)
                    can_symlink = True
                except OSError:
                    can_symlink = False
                if can_symlink:
                    with mock.patch.dict(os.environ, {"PATH": str(link_dir)}):
                        self.assertEqual(_resolve_external_binary("ffmpeg"), expected_pkg_bin)

                    if sys.platform == "win32":
                        bad_shim_dir = tmp_dir / "bad_shim_links"
                        bad_shim_dir.mkdir()
                        os.symlink(shim_dir / "ffmpeg.cmd", bad_shim_dir / "ffmpeg.exe")
                        with mock.patch.dict(os.environ, {"PATH": str(bad_shim_dir)}):
                            self.assertIsNone(_resolve_external_binary("ffmpeg"))

                        bad_cwd_dir = tmp_dir / "bad_cwd_links"
                        bad_cwd_dir.mkdir()
                        os.symlink(cwd_dir / "ffmpeg.exe", bad_cwd_dir / "ffmpeg.exe")
                        with mock.patch.dict(os.environ, {"PATH": str(bad_cwd_dir)}):
                            self.assertIsNone(_resolve_external_binary("ffmpeg"))

                # 8) End-to-end doctor inside untrusted CWD never resolves or executes local ffmpeg.cmd/ffmpeg.exe
                if sys.platform == "win32":
                    with mock.patch.dict(os.environ, {"PATH": untrusted_path}), mock.patch(
                        "legends_captions.cli.subprocess.Popen",
                        side_effect=AssertionError("Must not execute CWD binaries"),
                    ):
                        code, out, err = self.run_main(["doctor"])
                    self.assertEqual(code, 0, msg=err)
                    report = json.loads(out)
                    self.assertIsNone(report["ffmpeg"])
                    self.assertIsNone(report["ffprobe"])
            finally:
                os.chdir(orig_cwd)


class SecurityRemediationRegressionTests(unittest.TestCase):
    def run_main(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_max_caption_tokens_enforced_across_cli_inputs(self) -> None:
        self.assertEqual(MAX_CAPTION_TOKENS, 200_000)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            big_json = tmp_dir / "many.json"
            big_json.write_text(json.dumps(["a " * 15]), encoding="utf-8")
            big_jsonl = tmp_dir / "many.words.jsonl"
            big_jsonl.write_text(
                "".join(json.dumps({"word": "w", "start": i * 0.1, "end": (i + 1) * 0.1}) + "\n" for i in range(11)),
                encoding="utf-8",
            )
            ok_jsonl = tmp_dir / "ok.words.jsonl"
            ok_jsonl.write_text(
                "".join(json.dumps({"word": "w", "start": i * 0.1, "end": (i + 1) * 0.1}) + "\n" for i in range(10)),
                encoding="utf-8",
            )

            with mock.patch("legends_captions.cli.MAX_CAPTION_TOKENS", 10):
                code_json, _, err_json = self.run_main(["render-ass", "--input", str(big_json)])
                self.assertEqual(code_json, 2)
                self.assertIn("tokens", err_json.lower())

                code_jsonl, _, err_jsonl = self.run_main(["normalize", "--input", str(big_jsonl)])
                self.assertEqual(code_jsonl, 2)
                self.assertIn("tokens", err_jsonl.lower())

                code_inline_norm, _, err_inline_norm = self.run_main(["normalize", *(["word"] * 11)])
                self.assertEqual(code_inline_norm, 2)
                self.assertIn("tokens", err_inline_norm.lower())

                code_inline_ass, _, err_inline_ass = self.run_main(["render-ass", *(["word"] * 11)])
                self.assertEqual(code_inline_ass, 2)
                self.assertIn("tokens", err_inline_ass.lower())

                code_ok, _, err_ok = self.run_main(["normalize", "--input", str(ok_jsonl)])
                self.assertEqual(code_ok, 0, msg=err_ok)

    def test_deeply_nested_json_and_jsonl_fail_closed_with_exit_2(self) -> None:
        nested = "[" * 5000 + "]" * 5000
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            deep_jsonl = tmp_dir / "deep.words.jsonl"
            deep_jsonl.write_text(
                '{"word": "ok", "start": 0.0, "end": 0.4}\n{"word": "deep", "x": ' + nested + "}\n",
                encoding="utf-8",
            )
            deep_json = tmp_dir / "deep.json"
            deep_json.write_text(nested, encoding="utf-8")
            deep_cfg = tmp_dir / "deep_cfg.json"
            deep_cfg.write_text('{"x": ' + nested + "}", encoding="utf-8")

            code_jsonl, _, err_jsonl = self.run_main(["render-ass", "--input", str(deep_jsonl)])
            self.assertEqual(code_jsonl, 2)
            self.assertIn("line 2", err_jsonl)
            self.assertIn("nesting depth", err_jsonl.lower())

            code_norm, _, err_norm = self.run_main(["normalize", "--input", str(deep_jsonl)])
            self.assertEqual(code_norm, 2)
            self.assertIn("line 2", err_norm)

            code_json, _, err_json = self.run_main(["render-ass", "--input", str(deep_json)])
            self.assertEqual(code_json, 2)
            self.assertIn("nesting depth", err_json.lower())

            # Depth just above MAX_JSON_DEPTH must also fail closed across all JSON loaders,
            # even on runtimes where C json.loads accepts deep nesting without RecursionError.
            moderate_nested = "[" * 70 + "]" * 70
            moderate_json = tmp_dir / "depth70.json"
            moderate_json.write_text(moderate_nested, encoding="utf-8")
            code_mod, _, err_mod = self.run_main(["render-ass", "--input", str(moderate_json)])
            self.assertEqual(code_mod, 2)
            self.assertIn("nesting depth", err_mod.lower())

            code_cfg, _, err_cfg = self.run_main(["doctor", "--config", str(deep_cfg)])
            self.assertEqual(code_cfg, 2)
            self.assertIn("nesting depth", err_cfg.lower())

        with self.assertRaises(ValueError):
            _tokens_from_json_payload(nested)

        # Brackets inside string values must not count toward nesting depth.
        string_brackets = '{"word": "' + ("[" * 200) + '", "start": 0.0, "end": 0.5}'
        tokens = _tokens_from_json_payload(string_brackets)
        self.assertEqual(len(tokens), 1)
        self.assertEqual(tokens[0].text, "[" * 200)

        # Unterminated large strings (including escaped quotes and trailing backslash)
        # must fail cleanly in linear time without quadratic finditer rescanning.
        for unterminated in (
            '{"word": "' + ("a" * 50_000),
            '{"word": "' + (r'\"' * 50_000),
            '{"word": "' + (r'\"' * 50_000) + "\\",
        ):
            t0 = time.monotonic()
            with self.assertRaises(ValueError):
                _tokens_from_json_payload(unterminated)
            self.assertLess(time.monotonic() - t0, 1.0)

    def test_utf8_bom_accepted_at_start_and_rejected_mid_file(self) -> None:
        bom = b"\xef\xbb\xbf"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # BOM-prefixed .words.jsonl
            bom_jsonl = tmp_dir / "bom.words.jsonl"
            bom_jsonl.write_bytes(
                bom
                + (
                    json.dumps(_make_youtube_word_row("low", 0.0, 0.3, 0))
                    + "\n"
                    + json.dumps(_make_youtube_word_row("raw", 0.3, 0.6, 1))
                    + "\n"
                ).encode("utf-8")
            )
            code_jsonl, out_jsonl, err_jsonl = self.run_main(["normalize", "--input", str(bom_jsonl)])
            self.assertEqual(code_jsonl, 0, msg=err_jsonl)
            self.assertEqual(out_jsonl.strip(), "LoRA")

            # BOM-prefixed .json object
            bom_json = tmp_dir / "bom.json"
            bom_json.write_bytes(bom + b'{"words": [{"word": "hello", "start": 0.0, "end": 0.5}]}\n')
            code_json, out_json, err_json = self.run_main(["normalize", "--input", str(bom_json), "--uppercase"])
            self.assertEqual(code_json, 0, msg=err_json)
            self.assertEqual(out_json.strip(), "HELLO")

            # BOM-prefixed polyglot JSONL saved as .json
            bom_poly = tmp_dir / "bom_poly.json"
            bom_poly.write_bytes(
                bom
                + b'{"word": "hello", "start": 0.0, "end": 0.4}\n{"word": "world", "start": 0.4, "end": 0.8}\n'
            )
            code_poly, out_poly, err_poly = self.run_main(["normalize", "--input", str(bom_poly), "--uppercase"])
            self.assertEqual(code_poly, 0, msg=err_poly)
            self.assertEqual(out_poly.strip(), "HELLO WORLD")

            # BOM-prefixed --config
            bom_cfg = tmp_dir / "bom_cfg.json"
            bom_cfg.write_bytes(bom + b'{"profile": "bom_profile"}\n')
            with mock.patch("legends_captions.cli._resolve_external_binary", return_value=None):
                code_cfg, out_cfg, err_cfg = self.run_main(["doctor", "--config", str(bom_cfg)])
            self.assertEqual(code_cfg, 0, msg=err_cfg)
            self.assertEqual(json.loads(out_cfg)["config_profile"], "bom_profile")

            # Mid-file BOM on line 2 must still be rejected
            mid_bom = tmp_dir / "mid_bom.words.jsonl"
            mid_bom.write_bytes(
                b'{"word": "ok", "start": 0.0, "end": 0.3}\n'
                + bom
                + b'{"word": "bad", "start": 0.3, "end": 0.6}\n'
            )
            code_mid, _, err_mid = self.run_main(["normalize", "--input", str(mid_bom)])
            self.assertEqual(code_mid, 2)
            self.assertIn("line 2", err_mid)

        # Direct string payload with leading BOM
        tokens = _tokens_from_json_payload('\ufeff{"word": "direct", "start": 0.0, "end": 0.5}\n')
        self.assertEqual([t.text for t in tokens], ["direct"])

    def test_atomic_dual_output_preflight_collision_and_oserror_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ledger = tmp_dir / "ok.words.jsonl"
            ledger.write_text(json.dumps(_make_youtube_word_row("hello", 0.0, 0.5, 0)) + "\n", encoding="utf-8")
            existing_dir = tmp_dir / "existing_dir"
            existing_dir.mkdir()
            manifest_out = tmp_dir / "should_not_exist.json"
            ass_out = tmp_dir / "should_not_exist.ass"

            # Directory --output under --overwrite must fail BEFORE creating --manifest-output
            code_dir_out, _, err_dir_out = self.run_main(
                [
                    "render-ass",
                    "--input",
                    str(ledger),
                    "--output",
                    str(existing_dir),
                    "--manifest-output",
                    str(manifest_out),
                    "--overwrite",
                ]
            )
            self.assertEqual(code_dir_out, 2)
            self.assertIn("non-regular", err_dir_out.lower())
            self.assertFalse(manifest_out.exists())

            # Directory --manifest-output under --overwrite must fail BEFORE creating --output
            code_dir_man, _, err_dir_man = self.run_main(
                [
                    "render-ass",
                    "--input",
                    str(ledger),
                    "--output",
                    str(ass_out),
                    "--manifest-output",
                    str(existing_dir),
                    "--overwrite",
                ]
            )
            self.assertEqual(code_dir_man, 2)
            self.assertIn("non-regular", err_dir_man.lower())
            self.assertFalse(ass_out.exists())

            # Colliding --output and --manifest-output must fail BEFORE writing anything
            same_path = tmp_dir / "same.ass"
            alt_same = tmp_dir / "SAME.ASS" if sys.platform == "win32" else tmp_dir / "." / "same.ass"
            for extra in ([], ["--overwrite"]):
                code_col, _, err_col = self.run_main(
                    [
                        "render-ass",
                        "--input",
                        str(ledger),
                        "--output",
                        str(same_path),
                        "--manifest-output",
                        str(alt_same),
                        *extra,
                    ]
                )
                self.assertEqual(code_col, 2)
                self.assertIn("same path", err_col.lower())
                self.assertFalse(same_path.exists())

            # OSError subclasses (PermissionError, NotADirectoryError) fail cleanly with exit 2
            with mock.patch(
                "legends_captions.cli._read_safe_text_file",
                side_effect=PermissionError("access denied"),
            ):
                code_perm, _, err_perm = self.run_main(["normalize", "--input", str(ledger)])
            self.assertEqual(code_perm, 2)
            self.assertIn("access denied", err_perm)

            with mock.patch(
                "legends_captions.cli._read_safe_text_file",
                side_effect=NotADirectoryError("not a directory"),
            ):
                code_nad, _, err_nad = self.run_main(["normalize", "--input", str(ledger)])
            self.assertEqual(code_nad, 2)
            self.assertIn("not a directory", err_nad)

            if sys.platform == "win32":
                code_badname, _, err_badname = self.run_main(["normalize", "--input", str(tmp_dir / "bad*name?.words.jsonl")])
                self.assertEqual(code_badname, 2)
                self.assertIn("error:", err_badname)

    def test_write_safe_file_kernel_atomic_no_overwrite_and_posix_safe_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            target = tmp_dir / "atomic.ass"
            _write_safe_file(target, "line1\nline2\n", overwrite=False, label="test")
            raw = target.read_bytes()
            self.assertEqual(raw, b"line1\nline2\n")
            self.assertNotIn(b"\r", raw)

            # Simulate concurrent creation race after preflight: os.open with O_CREAT|O_EXCL refuses to clobber
            raced = tmp_dir / "raced.ass"
            raced.write_text("existing-winner\n", encoding="utf-8")
            with mock.patch("legends_captions.cli._preflight_output_target", return_value=None):
                with self.assertRaises(FileExistsError):
                    _write_safe_file(raced, "clobber-attempt\n", overwrite=False, label="test")
            self.assertEqual(raced.read_text(encoding="utf-8"), "existing-winner\n")

            # Verify POSIX input open uses O_RDONLY | O_NOFOLLOW | O_NONBLOCK and converts ELOOP to ValueError
            sample = tmp_dir / "sample.json"
            sample.write_bytes(b'{"ok": true}\n')
            seen_flags: list[int] = []
            real_os_open = os.open

            def fake_posix_open(path_str, flags, *args):
                seen_flags.append(flags)
                # Strip simulated POSIX bits before calling real Win32 os.open
                win_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
                return real_os_open(path_str, win_flags)

            with mock.patch("legends_captions.cli.sys.platform", "linux"), mock.patch(
                "legends_captions.cli.os.O_NOFOLLOW", 0x20000, create=True
            ), mock.patch(
                "legends_captions.cli.os.O_NONBLOCK", 0x800, create=True
            ), mock.patch("legends_captions.cli.os.open", side_effect=fake_posix_open):
                text = _read_safe_text_file(sample, max_bytes=1024, label="sample")
            self.assertEqual(text, '{"ok": true}\n')
            self.assertEqual(len(seen_flags), 1)
            self.assertEqual(seen_flags[0] & (0x20000 | 0x800), 0x20000 | 0x800)

            eloop_code = getattr(errno, "ELOOP", 40)
            with mock.patch("legends_captions.cli.sys.platform", "linux"), mock.patch(
                "legends_captions.cli.errno.ELOOP", eloop_code, create=True
            ), mock.patch(
                "legends_captions.cli.os.open",
                side_effect=OSError(eloop_code, "Too many levels of symbolic links"),
            ):
                with self.assertRaises(ValueError) as ctx:
                    _read_safe_text_file(sample, max_bytes=1024, label="sample")
                self.assertIn("symlink", str(ctx.exception).lower())

    def test_empty_text_does_not_shadow_valid_word_field(self) -> None:
        tokens = _tokens_from_json_payload(
            [
                {"text": "", "word": "LoRA", "start": 0.0, "end": 0.5},
                {"word": "   ", "text": "Seedance", "start": 0.5, "end": 1.0},
                {"word": "", "text": "", "token": "2.0", "start": 1.0, "end": 1.5},
            ]
        )
        self.assertEqual(
            [(t.text, t.start, t.end) for t in tokens],
            [("LoRA", 0.0, 0.5), ("Seedance", 0.5, 1.0), ("2.0", 1.0, 1.5)],
        )
        with self.assertRaises(ValueError):
            _tokens_from_json_payload([{"word": "LoRA", "text": 42, "start": 0.0, "end": 0.5}])

    def test_large_json_int_overflow_and_borderline_config_recursion_fail_closed(self) -> None:
        huge_int = "9" * 310
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            overflow_jsonl = tmp_dir / "overflow.words.jsonl"
            overflow_jsonl.write_text(
                f'{{"word": "hi", "start": {huge_int}, "end": 1.0}}\n',
                encoding="utf-8",
            )
            code_ov, _, err_ov = self.run_main(["render-ass", "--input", str(overflow_jsonl)])
            self.assertEqual(code_ov, 2)
            self.assertIn("finite number", err_ov)
            self.assertIn("overflow.words.jsonl at line 1", err_ov)

            overflow_json = tmp_dir / "overflow.json"
            overflow_json.write_text(
                f'{{"words": [{{"word": "hi", "start": 0.0, "end": {huge_int}}}]}}\n',
                encoding="utf-8",
            )
            code_ov_json, _, err_ov_json = self.run_main(["normalize", "--input", str(overflow_json)])
            self.assertEqual(code_ov_json, 2)
            self.assertIn("finite number", err_ov_json)

            # Direct helper overflow guards
            with self.assertRaises(ValueError):
                _resolve_render_policy(
                    SimpleNamespace(start=0.0, duration=10**400, input=None, text=["hi"])
                )
            with self.assertRaises(ValueError):
                AssEvent(start=10**400, end=1.0, text="hi")
            with self.assertRaises(ValueError):
                ass_time(10**400)

            # Borderline depth-995 --config (passes C json.loads on 3.12+ and hits depth cap on 3.11)
            borderline_cfg = tmp_dir / "borderline_cfg.json"
            borderline_cfg.write_text('{"profile": ' + "[" * 995 + "]" * 995 + "}", encoding="utf-8")
            with mock.patch("legends_captions.cli._resolve_external_binary", return_value=None):
                code_cfg, _, err_cfg = self.run_main(["doctor", "--config", str(borderline_cfg)])
            self.assertEqual(code_cfg, 2)
            self.assertTrue(
                "profile" in err_cfg.lower() or "nesting depth" in err_cfg.lower(),
                msg=err_cfg,
            )

            # Non-string profile (nested list and int) rejected; null profile accepted
            for bad_payload in ('{"profile": [[[]]]}\n', '{"profile": 123}\n'):
                bad_profile_cfg = tmp_dir / "bad_profile.json"
                bad_profile_cfg.write_text(bad_payload, encoding="utf-8")
                code_bad_prof, _, err_bad_prof = self.run_main(["doctor", "--config", str(bad_profile_cfg)])
                self.assertEqual(code_bad_prof, 2)
                self.assertIn("string or null", err_bad_prof.lower())

            null_profile_cfg = tmp_dir / "null_profile.json"
            null_profile_cfg.write_text('{"profile": null}\n', encoding="utf-8")
            with mock.patch("legends_captions.cli._resolve_external_binary", return_value=None):
                code_null_prof, out_null_prof, err_null_prof = self.run_main(
                    ["doctor", "--config", str(null_profile_cfg)]
                )
            self.assertEqual(code_null_prof, 0, msg=err_null_prof)
            self.assertIsNone(json.loads(out_null_prof)["config_profile"])

        # Residual RecursionError anywhere in a command fails closed with exit 2
        with mock.patch("legends_captions.cli.command_policy_report", side_effect=RecursionError("depth limit")):
            code_rec, _, err_rec = self.run_main(["policy-report"])
        self.assertEqual(code_rec, 2)
        self.assertIn("depth limit", err_rec)

    def test_cp1252_stdout_reconfigured_to_utf8_for_escape_ass_and_utf8_jsonl(self) -> None:
        # In-memory StringIO test doubles are left untouched
        buf_out = io.StringIO()
        buf_err = io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            _configure_utf8_stdio()
        self.assertIsInstance(buf_out, io.StringIO)
        self.assertIsInstance(buf_err, io.StringIO)

        repo_src = str(Path(__file__).resolve().parents[1] / "src")
        base_env = os.environ.copy()
        base_env["PYTHONPATH"] = repo_src
        base_env["PYTHONUTF8"] = "0"
        base_env["PYTHONIOENCODING"] = "cp1252"

        # 1) render-ass r"C:\New" emits U+2060 safely on cp1252 piped stdout
        proc_ass = subprocess.run(
            [sys.executable, "-m", "legends_captions.cli", "render-ass", r"C:\New"],
            env=base_env,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc_ass.returncode, 0, msg=proc_ass.stderr.decode("utf-8", errors="replace"))
        ass_stdout = proc_ass.stdout.decode("utf-8", errors="strict")
        self.assertIn("C:\\\u2060New", ass_stdout)

        # 2) On Windows, also verify default piped stdout with PYTHONUTF8 and PYTHONIOENCODING unset
        if sys.platform == "win32":
            native_env = os.environ.copy()
            native_env["PYTHONPATH"] = repo_src
            native_env.pop("PYTHONUTF8", None)
            native_env.pop("PYTHONIOENCODING", None)
            proc_win = subprocess.run(
                [sys.executable, "-m", "legends_captions.cli", "render-ass", r"C:\New"],
                env=native_env,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc_win.returncode, 0, msg=proc_win.stderr.decode("utf-8", errors="replace"))
            self.assertIn("C:\\\u2060New", proc_win.stdout.decode("utf-8", errors="strict"))

        # 3) normalize & render-ass on UTF-8 *.words.jsonl with non-cp1252 tokens succeed on cp1252 stdout
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "utf8_tokens.words.jsonl"
            rows = [
                _make_youtube_word_row("⚡", 0.0, 0.3, 0),
                _make_youtube_word_row("→", 0.3, 0.6, 1),
                _make_youtube_word_row("日本語", 0.6, 1.0, 2),
            ]
            ledger.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                encoding="utf-8",
            )
            proc_norm = subprocess.run(
                [sys.executable, "-m", "legends_captions.cli", "normalize", "--input", str(ledger)],
                env=base_env,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc_norm.returncode, 0, msg=proc_norm.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(proc_norm.stdout.decode("utf-8", errors="strict").strip(), "⚡ → 日本語")

            proc_render = subprocess.run(
                [sys.executable, "-m", "legends_captions.cli", "render-ass", "--input", str(ledger)],
                env=base_env,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc_render.returncode, 0, msg=proc_render.stderr.decode("utf-8", errors="replace"))
            render_stdout = proc_render.stdout.decode("utf-8", errors="strict")
            self.assertIn("⚡", render_stdout)
            self.assertIn("日本語", render_stdout)

    def test_lone_utf16_surrogates_macos_casefold_samefile_and_manifest_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ass_out = tmp_dir / "out.ass"
            man_out = tmp_dir / "man.json"

            # 1) Escaped lone UTF-16 surrogates in JSONL fail before writing either output
            surr_jsonl = tmp_dir / "surrogate.words.jsonl"
            surr_jsonl.write_text('{"word": "bad\\ud800word", "start": 0.0, "end": 0.5}\n', encoding="utf-8")
            code_sj, _, err_sj = self.run_main(
                [
                    "render-ass",
                    "--input",
                    str(surr_jsonl),
                    "--output",
                    str(ass_out),
                    "--manifest-output",
                    str(man_out),
                ]
            )
            self.assertEqual(code_sj, 2)
            self.assertIn("surrogate", err_sj.lower())
            self.assertIn("line 1", err_sj)
            self.assertFalse(ass_out.exists())
            self.assertFalse(man_out.exists())

            # 2) Escaped lone surrogate in .json and --config rejected; valid surrogate pair emoji accepted
            surr_json = tmp_dir / "surrogate.json"
            surr_json.write_text('{"words": [{"word": "ok\\udfff", "start": 0.0, "end": 0.5}]}\n', encoding="utf-8")
            code_sjson, _, err_sjson = self.run_main(["normalize", "--input", str(surr_json)])
            self.assertEqual(code_sjson, 2)
            self.assertIn("surrogate", err_sjson.lower())

            surr_cfg = tmp_dir / "surrogate_cfg.json"
            surr_cfg.write_text('{"profile": "bad\\ud800profile"}\n', encoding="utf-8")
            code_scfg, _, err_scfg = self.run_main(["doctor", "--config", str(surr_cfg)])
            self.assertEqual(code_scfg, 2)
            self.assertIn("surrogate", err_scfg.lower())

            valid_pair = tmp_dir / "emoji_pair.words.jsonl"
            valid_pair.write_text('{"word": "\\ud83d\\ude80", "start": 0.0, "end": 0.5}\n', encoding="utf-8")
            code_vp, out_vp, err_vp = self.run_main(["normalize", "--input", str(valid_pair)])
            self.assertEqual(code_vp, 0, msg=err_vp)
            self.assertEqual(out_vp.strip(), "\U0001f680")

            # 3) Pre-write ass_doc UTF-8 validation prevents orphan manifest even if build_ass_document returns a surrogate
            with mock.patch("legends_captions.cli.build_ass_document", return_value="bad\ud800ass\n"):
                code_doc, _, err_doc = self.run_main(
                    [
                        "render-ass",
                        "--output",
                        str(ass_out),
                        "--manifest-output",
                        str(man_out),
                        "hello",
                    ]
                )
            self.assertEqual(code_doc, 2)
            self.assertIn("utf-8", err_doc.lower())
            self.assertFalse(ass_out.exists())
            self.assertFalse(man_out.exists())

            # 4) macOS (darwin) casefold collision prevents dual-output clobbering
            lower_path = tmp_dir / "case_out.ass"
            upper_path = tmp_dir / "CASE_OUT.ASS"
            with mock.patch("legends_captions.cli.sys.platform", "darwin"):
                for extra in ([], ["--overwrite"]):
                    code_mac, _, err_mac = self.run_main(
                        [
                            "render-ass",
                            "--output",
                            str(lower_path),
                            "--manifest-output",
                            str(upper_path),
                            *extra,
                            "hello",
                        ]
                    )
                    self.assertEqual(code_mac, 2)
                    self.assertIn("same path", err_mac.lower())
                    self.assertFalse(lower_path.exists())

            # 5) os.path.samefile collision blocks hardlinked existing paths even under --overwrite
            hl_a = tmp_dir / "hard_a.ass"
            hl_b = tmp_dir / "hard_b.json"
            hl_a.write_text("original-content\n", encoding="utf-8")
            try:
                os.link(hl_a, hl_b)
                linked = True
            except OSError:
                linked = False
            if linked:
                code_hl, _, err_hl = self.run_main(
                    [
                        "render-ass",
                        "--output",
                        str(hl_a),
                        "--manifest-output",
                        str(hl_b),
                        "--overwrite",
                        "hello",
                    ]
                )
                self.assertEqual(code_hl, 2)
                self.assertIn("same path", err_hl.lower())
                self.assertEqual(hl_a.read_text(encoding="utf-8"), "original-content\n")
            else:
                with mock.patch("legends_captions.cli.os.path.samefile", return_value=True):
                    code_sf, _, err_sf = self.run_main(
                        [
                            "render-ass",
                            "--output",
                            str(hl_a),
                            "--manifest-output",
                            str(hl_b),
                            "--overwrite",
                            "hello",
                        ]
                    )
                    self.assertEqual(code_sf, 2)
                    self.assertIn("same path", err_sf.lower())

            # 6) Rollback unlinks a newly created manifest if writing output raises,
            #    but preserves a pre-existing manifest under --overwrite
            real_write = _write_safe_file

            def fail_on_ass_write(path: Path, content: str, *, overwrite: bool, label: str) -> None:
                if label == "--output file":
                    raise PermissionError("simulated output write failure")
                real_write(path, content, overwrite=overwrite, label=label)

            new_man = tmp_dir / "rollback_new.json"
            new_ass = tmp_dir / "rollback_new.ass"
            with mock.patch("legends_captions.cli._write_safe_file", side_effect=fail_on_ass_write):
                code_rb, _, err_rb = self.run_main(
                    [
                        "render-ass",
                        "--output",
                        str(new_ass),
                        "--manifest-output",
                        str(new_man),
                        "hello",
                    ]
                )
            self.assertEqual(code_rb, 2)
            self.assertIn("simulated output write failure", err_rb)
            self.assertFalse(new_ass.exists())
            self.assertFalse(new_man.exists())

            existing_man = tmp_dir / "existing_man.json"
            existing_man.write_text('{"prior": true}\n', encoding="utf-8")
            with mock.patch("legends_captions.cli._write_safe_file", side_effect=fail_on_ass_write):
                code_keep, _, err_keep = self.run_main(
                    [
                        "render-ass",
                        "--output",
                        str(new_ass),
                        "--manifest-output",
                        str(existing_man),
                        "--overwrite",
                        "hello",
                    ]
                )
            self.assertEqual(code_keep, 2)
            self.assertIn("simulated output write failure", err_keep)
            self.assertTrue(existing_man.exists())

    def test_check_release_detects_raw_crlf_in_text_files(self) -> None:
        script_path = Path(__file__).resolve().parents[1] / "scripts" / "check_release.py"
        spec = importlib.util.spec_from_file_location("check_release_mod", script_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            crlf_file = tmp_dir / "sample.py"
            crlf_file.write_bytes(b"x = 1\r\n")
            upper_json = tmp_dir / "UPPER.JSON"
            upper_json.write_bytes(b'{"ok": true}\r\n')
            upper_md = tmp_dir / "NOTES.MD"
            upper_md.write_bytes(b"\xef\xbb\xbfTitle \xe2\x80\x94 copy\n")
            issues = module.check(tmp_dir)
            self.assertTrue(any("CRLF" in item and "sample.py" in item for item in issues), msg=issues)
            self.assertTrue(any("CRLF" in item and "UPPER.JSON" in item for item in issues), msg=issues)
            self.assertTrue(any("UTF-8 BOM" in item and "NOTES.MD" in item for item in issues), msg=issues)
            self.assertTrue(any("Disallowed dash" in item and "NOTES.MD" in item for item in issues), msg=issues)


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
