from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from legends_captions.policy import (
    MAX_ACRONYM_LEN,
    SPOKEN_ACRONYMS,
    apply_caption_policy,
    normalize_text,
)


class CaptionPolicyTests(unittest.TestCase):
    def test_low_raw_normalizes_to_lora(self):
        result = apply_caption_policy(["low", "raw."])
        self.assertEqual(result.text, "LoRA.")
        self.assertEqual(result.decisions[0].category, "domain_term")

    def test_seedance_contextual_repair(self):
        self.assertEqual(
            normalize_text("it may not be as exacting 2.0,", uppercase=True),
            "IT MAY NOT BE AS EXCITING AS SEEDANCE 2.0,",
        )

    def test_what_does_this_unlock_repair(self):
        self.assertEqual(
            normalize_text("so what is this unlock?", uppercase=True),
            "SO WHAT DOES THIS UNLOCK?",
        )

    def test_sticking_to_30_repair(self):
        self.assertEqual(
            normalize_text("sticking the 30 frames a second makes more", uppercase=True),
            "STICKING TO 30 FRAMES A SECOND MAKES MORE",
        )

    def test_spoken_lora_letters_stay_highlightable(self):
        result = apply_caption_policy(["L", "O", "R", "A."])
        self.assertEqual(result.text, "L O R A.")
        self.assertTrue(all("spoken_acronym_letter" in token.flags for token in result.tokens))
        self.assertEqual(result.decisions[0].category, "spoken_acronym_timing")

    def test_joined_profanity_phrase_split(self):
        self.assertEqual(
            normalize_text("everyone needs to calm the fuckdown", uppercase=True),
            "EVERYONE NEEDS TO CALM THE FUCK DOWN",
        )

    def test_spoken_acronym_followed_by_single_letter_word(self):
        result = apply_caption_policy(["give", "l", "o", "r", "a", "a", "try"])
        self.assertEqual(result.text, "give L O R A a try")
        self.assertEqual(len(result.decisions), 1)
        self.assertEqual(result.decisions[0].category, "spoken_acronym_timing")
        self.assertEqual((result.decisions[0].span_start, result.decisions[0].span_end), (1, 5))
        self.assertTrue(all("spoken_acronym_letter" in tok.flags for tok in result.tokens[1:5]))
        self.assertNotIn("spoken_acronym_letter", result.tokens[5].flags)

        ui_result = apply_caption_policy(["give", "u", "i", "a", "try"])
        self.assertEqual(ui_result.text, "give U I a try")
        self.assertEqual((ui_result.decisions[0].span_start, ui_result.decisions[0].span_end), (1, 3))

        preceding_a = apply_caption_policy(["build", "a", "u", "i"])
        self.assertEqual(preceding_a.text, "build a U I")
        self.assertEqual((preceding_a.decisions[0].span_start, preceding_a.decisions[0].span_end), (2, 4))

        api_result = apply_caption_policy(["give", "a", "p", "i", "a", "shot"])
        self.assertEqual(api_result.text, "give A P I a shot")
        self.assertEqual((api_result.decisions[0].span_start, api_result.decisions[0].span_end), (1, 4))

    def test_mark_spoken_acronyms_is_linear_time(self):
        self.assertEqual(MAX_ACRONYM_LEN, max(len(a) for a in SPOKEN_ACRONYMS))
        started = time.perf_counter()
        result = apply_caption_policy(["a"] * 10000)
        elapsed = time.perf_counter() - started
        self.assertEqual(len(result.tokens), 10000)
        self.assertEqual(result.decisions, ())
        self.assertLess(elapsed, 2.0, f"Expected linear-time processing, took {elapsed:.3f}s")


if __name__ == "__main__":
    unittest.main()

