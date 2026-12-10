"""Deterministic recipe-intent regression tests (no MCP or AI provider needed)."""

import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.hinglish_nlu import parse_message


class RecipeIntentTests(unittest.TestCase):
    def assert_recipe(self, message: str, dish: str, ingredient: str) -> None:
        parsed = parse_message(message)
        self.assertEqual(parsed.intent, "recipe", message)
        self.assertEqual(parsed.dish, dish)
        self.assertIn(ingredient, [item.query for item in parsed.items])

    def test_dosa(self):
        self.assert_recipe("I want to make dosa", "Dosa", "rice")
        self.assert_recipe("dosa kaise banaye", "Dosa", "urad dal")

    def test_spoken_hindi_dosa(self):
        self.assert_recipe("मुझे डोसा की रेसिपी चाहिए।", "Dosa", "urad dal")
        self.assert_recipe("दोसे कैसे बनाएँ?", "Dosa", "rice")
        self.assert_recipe("मसाला डोसा बनाने के लिए क्या चाहिए", "Masala Dosa", "potato")

    def test_masala_dosa_wins_over_dosa(self):
        self.assert_recipe("masala dosa recipe", "Masala Dosa", "potato")

    def test_paneer_butter_masala(self):
        self.assert_recipe("paneer butter masala recipe", "Paneer Butter Masala", "paneer")

    def test_random_common_dishes(self):
        self.assert_recipe("how to make poha", "Poha", "poha")
        self.assert_recipe("I want to make pizza", "Pizza", "maida")
        self.assert_recipe("how to make tea", "Masala Chai", "chai")

    def test_unknown_dish_stays_recipe_not_order(self):
        parsed = parse_message("I want to make sushi")
        self.assertEqual(parsed.intent, "recipe_unknown")
        self.assertEqual(parsed.dish, "sushi")

    def test_order_phrases_are_not_hijacked(self):
        self.assertEqual(parse_message("2 Maggi de do").intent, "order")
        self.assertEqual(parse_message("2 maggi banana hai").intent, "order")
        self.assertEqual(parse_message("1 paneer de do").intent, "order")


if __name__ == "__main__":
    unittest.main()
