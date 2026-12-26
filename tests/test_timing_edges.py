"""Hermetic active-word timing edge-case tests (synthetic transcripts only).

No model downloads, no FFmpeg, no rendering of real footage. Every input here
is a hand-built word list so a timing regression shows up as a precise
Dialogue line diff instead of a bad client video.
"""
import contextlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from legends_captions.ass_builder import (
    MAX_TIMECODE_SECONDS,
    AssEvent,
    ass_time,
    build_ass_document,
    escape_ass,
)
from legends_captions.cli import _tokens_from_items, main
from legends_captions.policy import (
    CaptionToken,
    apply_caption_policy,
    distribute_timing,
    split_trailing_punctuation,
)


_DIALOGUE_RE = re.compile(
    r"^Dialogue: (?P<layer>\d+),(?P<start>\d+:\d{2}:\d{2}\.\d{2}),(?P<end>\d+:\d{2}:\d{2}\.\d{2}),"
    r"(?P<style>[^,]*),(?P<name>[^,]*),(?P<ml>\d+),(?P<mr>\d+),(?P<mv>\d+),(?P<effect>[^,]*),(?P<text>.*)$"
)


def parse_ass_time(value: str) -> float:
    hours, minutes, rest = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(rest)


def unescape_ass(text: str) -> str:
    """Inverse of escape_ass for text that had no control characters."""
    out = text.replace("\\N", "\n").replace("\\{", "{").replace("\\}", "}")
    return re.sub(r"\\⁠([Nnh])", r"\\\1", out)


def parse_dialogues(ass_doc: str) -> list[tuple[float, float, str]]:
    events = []
    for line in ass_doc.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        match = _DIALOGUE_RE.match(line)
        assert match is not None, line
        events.append((parse_ass_time(match["start"]), parse_ass_time(match["end"]), unescape_ass(match["text"])))
    return events


class RenderHarness(unittest.TestCase):
    def render(self, words: list[dict], *extra: str) -> list[tuple[float, float, str]]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.words.json"
            path.write_text(json.dumps({"words": words}), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(["render-ass", "--input", str(path), *extra])
        self.assertEqual(code, 0, stderr.getvalue())
        return parse_dialogues(stdout.getvalue())

    def assertNoOverlap(self, events: list[tuple[float, float, str]]) -> None:
        ordered = sorted(events)
        for (s1, e1, t1), (s2, _e2, t2) in zip(ordered, ordered[1:]):
            self.assertLessEqual(e1, s2 + 1e-9, f"{t1!r} [{s1},{e1}] overlaps {t2!r} starting {s2}")


class ZeroLengthAndOverlapTests(RenderHarness):
    def test_back_to_back_words_share_exact_boundaries(self):
        words = [
            {"word": "one", "start": 0.0, "end": 0.333333},
            {"word": "two", "start": 0.333333, "end": 0.666667},
            {"word": "three", "start": 0.666667, "end": 1.0},
        ]
        events = self.render(words)
        self.assertEqual([e[2] for e in events], ["one", "two", "three"])
        for left, right in zip(events, events[1:]):
            self.assertEqual(left[1], right[0])
        self.assertNoOverlap(events)

    def test_zero_length_word_is_extended_to_visible_duration(self):
        events = self.render([{"word": "pop", "start": 2.0, "end": 2.0}])
        self.assertEqual(events, [(2.0, 2.35, "pop")])

    def test_zero_length_multi_word_segment_scales_with_word_count(self):
        tokens = _tokens_from_items([{"text": "a b c", "start": 1.0, "end": 1.0}], 0.0)
        self.assertEqual([t.text for t in tokens], ["a", "b", "c"])
        self.assertAlmostEqual(tokens[0].start, 1.0)
        self.assertAlmostEqual(tokens[-1].end, 1.0 + 0.35 * 3)

    def test_end_before_start_is_rejected_with_location(self):
        with self.assertRaisesRegex(ValueError, "end .* precedes start"):
            _tokens_from_items([{"word": "x", "start": 2.0, "end": 1.0}], 0.0, source_name="w.jsonl", line_numbers=[7], strict_objects=True)

    def test_out_of_order_words_keep_input_order(self):
        events = self.render([
            {"word": "later", "start": 2.0, "end": 2.5},
            {"word": "earlier", "start": 1.0, "end": 1.5},
        ])
        self.assertEqual([e[2] for e in events], ["later", "earlier"])
        self.assertEqual(events[1][:2], (1.0, 1.5))

    def test_line_mode_spans_min_start_to_max_end_for_overlapping_words(self):
        events = self.render(
            [{"word": "a", "start": 1.0, "end": 1.6}, {"word": "b", "start": 1.2, "end": 1.5}],
            "--mode", "line",
        )
        self.assertEqual(events, [(1.0, 1.6, "a b")])

    def test_BUG3_overlapping_input_words_do_not_emit_overlapping_active_events(self):
        # Two active words on screen at once: libass collision handling stacks them.
        events = self.render([
            {"word": "a", "start": 1.0, "end": 1.6},
            {"word": "b", "start": 1.2, "end": 1.8},
        ])
        self.assertEqual(events, [(1.0, 1.2, "a"), (1.2, 1.8, "b")])
        self.assertNoOverlap(events)

        # Identical-start stacked words also separate cleanly without collapsing.
        triple = self.render([
            {"word": "a", "start": 1.0, "end": 1.5},
            {"word": "b", "start": 1.0, "end": 1.5},
            {"word": "c", "start": 1.0, "end": 1.5},
        ])
        self.assertNoOverlap(triple)
        for start, end, _ in triple:
            self.assertGreater(end, start)

    def test_BUG3_zero_length_extension_does_not_overlap_next_word(self):
        # Zero-length padding must clamp to the next word's start instead of overlapping it.
        events = self.render([
            {"word": "a", "start": 1.0, "end": 1.0},
            {"word": "b", "start": 1.1, "end": 1.5},
        ])
        self.assertEqual(events, [(1.0, 1.1, "a"), (1.1, 1.5, "b")])
        self.assertNoOverlap(events)

    def test_BUG4_sub_centisecond_word_stays_visible_after_rounding(self):
        # A 3ms word must remain visible after ASS centisecond rounding without overlapping next word.
        events = self.render([
            {"word": "a", "start": 1.001, "end": 1.004},
            {"word": "b", "start": 1.004, "end": 1.5},
        ])
        self.assertGreater(events[0][1], events[0][0])
        self.assertGreater(events[1][1], events[1][0])
        self.assertNoOverlap(events)

        # Standalone sub-centisecond word extends to visible 0.35s duration.
        solo = self.render([{"word": "a", "start": 1.001, "end": 1.004}])
        self.assertEqual(solo, [(1.0, 1.35, "a")])


class GapTests(RenderHarness):
    def test_word_mode_leaves_silence_gaps_blank(self):
        events = self.render([
            {"word": "before", "start": 0.0, "end": 0.5},
            {"word": "after", "start": 3.0, "end": 3.5},
        ])
        self.assertEqual(events, [(0.0, 0.5, "before"), (3.0, 3.5, "after")])

    def test_untimed_word_after_timed_word_starts_at_cursor(self):
        tokens = _tokens_from_items([
            {"word": "timed", "start": 4.0, "end": 4.2},
            {"word": "untimed"},
        ], 0.0)
        self.assertAlmostEqual(tokens[1].start, 4.2)
        self.assertAlmostEqual(tokens[1].end, 4.55)

    def test_untimed_string_items_advance_in_fixed_steps(self):
        tokens = _tokens_from_items(["one two", "three"], 10.0)
        expected = [(10.0, 10.35), (10.35, 10.7), (10.7, 11.05)]
        for token, (start, end) in zip(tokens, expected):
            self.assertAlmostEqual(token.start, start, places=9)
            self.assertAlmostEqual(token.end, end, places=9)
        for left, right in zip(tokens, tokens[1:]):
            self.assertEqual(left.end, right.start)

    def test_multi_word_segment_is_split_evenly_and_ends_exactly(self):
        tokens = _tokens_from_items([{"text": "one two three", "start": 0.0, "end": 1.0}], 0.0)
        self.assertEqual(tokens[-1].end, 1.0)
        for left, right in zip(tokens, tokens[1:]):
            self.assertEqual(left.end, right.start)

    def test_BUG2_correction_across_gap_keeps_unchanged_suffix_timing(self):
        # "c dance 2.0" -> "Seedance 2.0": the untouched "2.0" was spoken at 2.3-2.6
        # and keeps its exact timing instead of being pulled earlier across the gap.
        result = apply_caption_policy([
            CaptionToken("c", 1.0, 1.1),
            CaptionToken("dance", 2.0, 2.2),
            CaptionToken("2.0.", 2.3, 2.6),
        ])
        self.assertEqual([t.text for t in result.tokens], ["Seedance", "2.0."])
        self.assertAlmostEqual(result.tokens[0].start, 1.0)
        self.assertAlmostEqual(result.tokens[0].end, 2.2)
        self.assertAlmostEqual(result.tokens[1].start, 2.3)
        self.assertAlmostEqual(result.tokens[1].end, 2.6)

        # Unchanged prefixes also preserve their exact timing across gaps.
        prefix_result = apply_caption_policy([
            CaptionToken("calm", 0.0, 0.3),
            CaptionToken("the", 0.3, 0.4),
            CaptionToken("fuckdown", 0.6, 1.2),
        ])
        self.assertEqual([t.text for t in prefix_result.tokens], ["calm", "the", "fuck", "down"])
        expected_prefix_timings = [(0.0, 0.3), (0.3, 0.4), (0.6, 0.9), (0.9, 1.2)]
        for tok, (exp_start, exp_end) in zip(prefix_result.tokens, expected_prefix_timings):
            self.assertAlmostEqual(tok.start, exp_start, places=9)
            self.assertAlmostEqual(tok.end, exp_end, places=9)


class PunctuationAttachTests(unittest.TestCase):
    def test_trailing_punctuation_split(self):
        self.assertEqual(split_trailing_punctuation("raw?!"), ("raw", "?!"))
        self.assertEqual(split_trailing_punctuation("2.0."), ("2.0", "."))
        self.assertEqual(split_trailing_punctuation("2.0"), ("2.0", ""))
        self.assertEqual(split_trailing_punctuation("done.,"), ("done", ".,"))

    def test_final_punctuation_reattaches_to_last_replacement_word(self):
        result = apply_caption_policy(["low", "raw?!"])
        self.assertEqual(result.text, "LoRA?!")
        result = apply_caption_policy(["exacting", "2.0."])
        self.assertEqual(result.text, "exciting as Seedance 2.0.")

    def test_comma_inside_phrase_does_not_block_rule_and_is_dropped(self):
        # Interior punctuation is normalised away for matching; only the final mark survives.
        result = apply_caption_policy(["low,", "raw"])
        self.assertEqual(result.text, "LoRA")

    def test_spelled_acronym_keeps_trailing_period_on_last_letter(self):
        result = apply_caption_policy("a p i.".split())
        self.assertEqual(result.text, "A P I.")

    def test_interior_punctuation_breaks_spelled_acronym(self):
        result = apply_caption_policy("a. p i".split())
        self.assertEqual(result.text, "a. p i")
        self.assertEqual(result.decisions, ())

    def test_acronym_letters_keep_individual_timing(self):
        tokens = [CaptionToken("g", 0.0, 0.1), CaptionToken("p", 0.1, 0.25), CaptionToken("u", 0.25, 0.5)]
        result = apply_caption_policy(tokens)
        self.assertEqual([(t.text, t.start, t.end) for t in result.tokens], [("G", 0.0, 0.1), ("P", 0.1, 0.25), ("U", 0.25, 0.5)])

    def test_BUG5_ellipsis_and_wrapping_punctuation_still_match_rules(self):
        cases = (
            (["lora..."], "LoRA..."),
            (["lora\u2026"], "LoRA\u2026"),
            (["(lora)"], "(LoRA)"),
            (["\"lora\""], "\"LoRA\""),
            (["\u201clora\u201d"], "\u201cLoRA\u201d"),
            (["[lora]"], "[LoRA]"),
            (["(low", "raw)?"], "(LoRA)?"),
            (["exacting", "2.0..."], "exciting as Seedance 2.0..."),
        )
        for tokens, expected in cases:
            with self.subTest(tokens=tokens):
                self.assertEqual(apply_caption_policy(tokens).text, expected)


class OneToOneCorrectionTimingTests(unittest.TestCase):
    def test_single_token_correction_keeps_its_timing(self):
        result = apply_caption_policy([CaptionToken("lora", 3.1, 3.4)])
        self.assertEqual((result.tokens[0].text, result.tokens[0].start, result.tokens[0].end), ("LoRA", 3.1, 3.4))

    def test_distribute_timing_without_timing_returns_none_pairs(self):
        self.assertEqual(distribute_timing([CaptionToken("x")], 2), [(None, None), (None, None)])
        self.assertEqual(distribute_timing([CaptionToken("x", 1.0, 1.0)], 1), [(None, None)])
        self.assertEqual(distribute_timing([CaptionToken("x", 1.0, 2.0)], 0), [])

    def test_BUG1_same_length_correction_preserves_per_word_timing(self):
        # "what is this unlock" -> "what does this unlock" is 4->4; the aligner timings survive.
        source = [
            CaptionToken("what", 0.0, 0.2),
            CaptionToken("is", 0.2, 0.3),
            CaptionToken("this", 0.3, 0.9),
            CaptionToken("unlock", 0.9, 1.5),
        ]
        result = apply_caption_policy(source)
        self.assertEqual(result.text, "what does this unlock")
        self.assertEqual([(t.start, t.end) for t in result.tokens], [(s.start, s.end) for s in source])


class UnicodeAndRtlTests(RenderHarness):
    def test_rtl_arabic_and_hebrew_pass_through_with_marks(self):
        arabic = "مرحبا"
        hebrew = "שלום‏"
        events = self.render([
            {"word": arabic, "start": 0.0, "end": 0.5},
            {"word": hebrew, "start": 0.5, "end": 1.0},
        ], "--uppercase")
        self.assertEqual([e[2] for e in events], [arabic, hebrew])

    def test_uppercase_expands_sharp_s_and_keeps_timing(self):
        events = self.render([{"word": "straße", "start": 0.0, "end": 0.5}], "--uppercase")
        self.assertEqual(events, [(0.0, 0.5, "STRASSE")])

    def test_combining_marks_emoji_and_cjk_round_trip(self):
        words = ["café", "\U0001F525", "字幕", "नमस्ते"]
        events = self.render([{"word": w, "start": i * 0.4, "end": (i + 1) * 0.4} for i, w in enumerate(words)])
        self.assertEqual([e[2] for e in events], words)

    def test_lone_surrogate_in_word_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "surrogate"):
            _tokens_from_items([{"word": "bad\ud800"}], 0.0)

    def test_ass_literal_escapes_and_braces_round_trip(self):
        for raw in ("{\\b1}bold", "line\\Nbreak", "hard\\hspace", "a}b{c", "multi\nline"):
            with self.subTest(raw=raw):
                escaped = escape_ass(raw)
                self.assertNotRegex(escaped.replace("\\{", "").replace("\\}", ""), r"[{}]")
                self.assertEqual(unescape_ass(escaped), raw)


class LineWrapTests(RenderHarness):
    def test_line_mode_emits_single_unwrapped_event_for_long_text(self):
        # No max-chars wrapping exists in the product; ASS WrapStyle defaults to libass smart wrap.
        words = [{"word": f"word{i}", "start": i * 0.3, "end": (i + 1) * 0.3} for i in range(40)]
        events = self.render(words, "--mode", "line")
        self.assertEqual(len(events), 1)
        self.assertNotIn("\n", events[0][2])
        self.assertEqual(len(events[0][2].split(" ")), 40)
        self.assertAlmostEqual(events[0][1], 12.0)

    def test_newline_inside_word_text_becomes_hard_break(self):
        doc = build_ass_document([AssEvent(0.0, 1.0, "top\nbottom")])
        self.assertIn(",top\\Nbottom", doc)


class ExportRoundTripTests(RenderHarness):
    def test_ass_round_trip_preserves_text_and_order_within_half_centisecond(self):
        source = [
            {"word": "Legends", "start": 0.123, "end": 0.456},
            {"word": "{caption}", "start": 0.456, "end": 0.789},
            {"word": "100%", "start": 1.0, "end": 1.4049},
            {"word": "done.", "start": 61.2345, "end": 3600.0051},
        ]
        events = self.render(source)
        self.assertEqual([e[2] for e in events], [w["word"] for w in source])
        for (start, end, _), word in zip(events, source):
            self.assertLessEqual(abs(start - word["start"]), 0.005 + 1e-9)
            self.assertLessEqual(abs(end - word["end"]), 0.005 + 1e-9)

    def test_ass_document_header_and_event_format(self):
        doc = build_ass_document([AssEvent(0.0, 1.0, "x")], width=1080, height=1920)
        self.assertIn("PlayResX: 1080\nPlayResY: 1920\n", doc)
        self.assertTrue(doc.endswith("\n"))
        self.assertEqual(len(parse_dialogues(doc)), 1)

    def test_srt_and_vtt_exporters_are_not_shipped(self):
        # Only ASS export exists today; SRT and VTT exporters are not shipped.
        import legends_captions.ass_builder as ass_builder
        import legends_captions.cli as cli
        for module in (ass_builder, cli):
            names = {name.lower() for name in dir(module)}
            self.assertFalse(any("srt" in name or "vtt" in name for name in names))


class FrameRateRoundingTests(unittest.TestCase):
    NTSC_RATES = {"23.976": (24000, 1001), "29.97": (30000, 1001), "59.94": (60000, 1001)}

    def test_ntsc_frame_boundaries_quantize_within_half_centisecond(self):
        for label, (num, den) in self.NTSC_RATES.items():
            with self.subTest(fps=label):
                previous = None
                for frame in range(0, num // den * 120):  # two minutes of frames
                    t = frame * den / num
                    stamp = ass_time(t)
                    self.assertLessEqual(abs(parse_ass_time(stamp) - t), 0.005 + 1e-9)
                    if previous is not None:
                        # every NTSC frame is >10ms, so distinct frames never collapse.
                        self.assertNotEqual(stamp, previous)
                    previous = stamp

    def test_ntsc_frames_one_hour_in_stay_precise(self):
        for label, (num, den) in self.NTSC_RATES.items():
            with self.subTest(fps=label):
                frame = int(3600 * num / den)
                t = frame * den / num
                self.assertLessEqual(abs(parse_ass_time(ass_time(t)) - t), 0.005 + 1e-9)

    def test_rounding_carries_across_minute_and_hour(self):
        self.assertEqual(ass_time(59.995), "0:01:00.00")
        self.assertEqual(ass_time(3599.996), "1:00:00.00")
        self.assertEqual(ass_time(MAX_TIMECODE_SECONDS), "24:00:00.00")

    def test_negative_and_negative_zero_clamp_to_zero(self):
        self.assertEqual(ass_time(-0.0), "0:00:00.00")
        self.assertEqual(ass_time(-0.004), "0:00:00.00")

    def test_rounding_is_monotonic_for_increasing_times(self):
        stamps = [ass_time(i / 1000) for i in range(0, 5000)]
        values = [parse_ass_time(s) for s in stamps]
        self.assertEqual(values, sorted(values))

    def test_adjacent_word_boundary_rounds_identically_on_both_sides(self):
        boundary = 17 * 1001 / 30000
        doc = build_ass_document([AssEvent(0.0, boundary, "a"), AssEvent(boundary, 1.0, "b")])
        (s1, e1, _), (s2, e2, _) = parse_dialogues(doc)
        self.assertEqual(e1, s2)


if __name__ == "__main__":
    unittest.main()
