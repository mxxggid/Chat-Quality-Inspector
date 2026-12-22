import unittest
from pathlib import Path
from chat_txt_converter import read_json_file
from inspect_chat import review
from bkf_feishu_three_shop_sync import make_feishu_rows, row_dedupe_key
from datetime import date


class ChatTest(unittest.TestCase):
    def test_roles(self):
        rules = read_json_file(Path("rules.json"))
        a, b = read_json_file(Path("sample.json"))
        self.assertEqual(review(a, rules)["status"], "通过")
        self.assertEqual(len(review(b, rules)["issues"]), 2)
        self.assertEqual(review({}, rules)["status"], "待复核")

    def test_key(self):
        a, b = read_json_file(Path("sample.json"))
        rows = make_feishu_rows([a, b, a], date(2026, 1, 1), False)
        keys = {row_dedupe_key(row["fields"]) for row in rows}
        self.assertEqual(len(keys), 2)
