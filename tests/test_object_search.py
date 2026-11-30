"""Offline tests for open-vocabulary object-search phrase parsing."""

import unittest

from brain.object_search import extract_search_target, parse_vocabulary


class ExtractSearchTargetTests(unittest.TestCase):
    def test_find_requests(self):
        self.assertEqual(extract_search_target("find my water bottle"), "water bottle")
        self.assertEqual(extract_search_target("Please find the keys."), "keys")
        self.assertEqual(extract_search_target("can you look for a red mug"), "red mug")
        self.assertEqual(extract_search_target("search for scissors"), "scissors")

    def test_where_and_see_requests(self):
        self.assertEqual(extract_search_target("where is my phone"), "phone")
        self.assertEqual(extract_search_target("do you see a fire extinguisher"), "fire extinguisher")
        self.assertEqual(extract_search_target("can you see the remote"), "remote")

    def test_trailing_filler_removed(self):
        self.assertEqual(extract_search_target("find my keys in front of me please"), "keys")

    def test_non_object_requests_rejected(self):
        self.assertIsNone(extract_search_target("find out what time it is"))
        self.assertIsNone(extract_search_target("what can you see"))
        self.assertIsNone(extract_search_target("where is my memory of yesterday afternoon at school"))
        self.assertIsNone(extract_search_target("can you see"))
        self.assertIsNone(extract_search_target(""))

    def test_parse_vocabulary(self):
        self.assertEqual(
            parse_vocabulary("Keys, water bottle, keys,, "),
            ["keys", "water bottle"],
        )


if __name__ == "__main__":
    unittest.main()
