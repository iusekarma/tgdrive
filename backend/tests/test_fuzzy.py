"""What a fuzzy search matches, and how close it counts."""
import unittest

from app.fuzzy import EXACT, SKIPPED, TYPO, Fuzzy, fold


def cost(query: str, name: str) -> int | None:
    return Fuzzy(query).cost(fold(name))


class FuzzyTest(unittest.TestCase):
    def check(self, wanted, *pairs):
        for query, name in pairs:
            with self.subTest(query=query, name=name):
                self.assertEqual(cost(query, name), wanted)

    def test_as_typed(self):
        self.check(EXACT, ("BEACH", "Rome beach.jpg"), ("each", "beach"), ("cafe", "Café.txt"), ("CAFÉ", "cafe"),
                   ("beach rome", "Rome Beach"), ("2024", "IMG_20240301.jpg"))

    def test_typos(self):
        self.check(TYPO, ("vaction", "Vacation 2024"), ("beahc", "Beach.png"), ("ebach", "beach"), ("beech", "beach"),
                   ("beacch", "beach"), ("each", "eahc"), ("documnets", "My Documents"), ("vacaton", "vacations"))
        self.check(None, ("rome", "from"), ("cat", "cut"), ("beech", "bench press".replace("n", "xx")), ("beach", "notes.txt"))

    def test_letters_left_out(self):
        self.check(SKIPPED, ("vctn", "Vacation"), ("itbch", "Italy Beach"), ("img2024", "IMG_2024.jpg"),
                   ("bch", "a beach"))
        # Not from the middle of a word, too far apart, too few or out of order.
        self.check(None, ("tly", "Italy"), ("vnx", "vacation x".replace(" ", "")), ("bh", "beach"), ("hcb", "beach"))

    def test_numbers_have_to_be_right(self):
        self.check(None, ("2024", "2023"), ("2024", "2 0 2 4"), ("img2024", "IMG_2023"), ("img24", "IMG_2034"))

    def test_every_word_has_to_match(self):
        self.assertEqual(cost("rome vctn beahc", "Rome Vacation Beach"), SKIPPED + TYPO)
        self.assertIsNone(cost("rome paris", "Rome Beach"))

    def test_long_words_stay_quick(self):
        self.assertIsNone(cost("a" * 199 + "b", "a a" * 80 + "c"))
        self.assertIsNotNone(cost("ab" * 60, "a b " * 60))


if __name__ == "__main__":
    unittest.main()
