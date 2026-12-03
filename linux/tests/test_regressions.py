"""Регрессионные тесты без тяжёлых зависимостей.

Запуск: PYTHONPATH=linux python -m unittest discover -s linux/tests -q
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import flight_match, overpass, updates, vegetation  # noqa: E402


class Regressions(unittest.TestCase):
    def test_flight_match_has_sys_for_fallback(self):
        # В fallback-сообщении OpenSky используется sys.executable.
        self.assertTrue(hasattr(flight_match, "sys"))
        self.assertTrue(flight_match.sys.executable)

    def test_is_newer(self):
        self.assertTrue(updates.is_newer("1.0.5", "1.0.4"))
        self.assertFalse(updates.is_newer("1.0.4", "1.0.4"))
        self.assertFalse(updates.is_newer("1.0.3", "1.0.4"))

    def test_plant_search_ignores_yo(self):
        self.assertEqual(vegetation._norm("Берёза"), "береза")
        self.assertIn("береза", vegetation._norm("Берёза повислая"))

    def test_overpass_mirror_order_and_cooldown(self):
        overpass._good[:] = []
        overpass._cooldown.clear()
        order = overpass.mirrors("https://primary.example/api")
        self.assertEqual(order[0], "https://primary.example/api")
        overpass._cool(order[0], "limit")
        order = overpass.mirrors("https://primary.example/api")
        self.assertNotEqual(order[0], "https://primary.example/api")
        self.assertIn("https://primary.example/api", order)

    def test_check_skips_when_disabled(self):
        self.assertIsNone(updates.check({"offline_mode": True}))
        self.assertIsNone(updates.check({"check_updates": False}))


if __name__ == "__main__":
    unittest.main()
