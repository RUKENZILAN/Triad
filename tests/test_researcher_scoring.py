import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

import config
import db
import researcher


class ResearcherScoringTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(db.SCHEMA)
        self.connection.execute("INSERT INTO themes VALUES(?,?,?)", ("theme", "Theme", "Cause"))

    def tearDown(self):
        self.connection.close()

    def add_feedback(self, ext_id, created_at, segment, arr, account_key):
        self.connection.execute(
            "INSERT INTO feedback(source,ext_id,created_at,text,segment,arr,theme_key,account_key) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("test", ext_id, created_at, "Long enough test feedback", segment, arr, "theme", account_key),
        )

    def test_arr_is_deduplicated_per_account_and_unknown_exposure_uses_max(self):
        now = datetime.now(timezone.utc)
        recent_utc = (now - timedelta(minutes=30)).isoformat()
        recent_offset = (now - timedelta(minutes=15)).astimezone(
            timezone(timedelta(hours=5))
        ).isoformat()
        self.add_feedback("account-high", recent_utc, "enterprise", 48000, "acme")
        self.add_feedback("account-low", recent_offset, "enterprise", 40000, "acme")
        self.add_feedback("unknown-high", recent_utc, "consumer", 5000, None)
        self.add_feedback("unknown-low", recent_offset, "consumer", 1000, None)

        result = researcher.score(self.connection, days=1)[0]
        expected_impact = (
            config.SEGMENT_WEIGHTS["enterprise"] * (1 + 48000 / config.ARR_UNIT)
            + config.SEGMENT_WEIGHTS["consumer"] * (1 + 5000 / config.ARR_UNIT)
        )
        self.assertEqual(result["count"], 4)
        self.assertEqual(result["unique_accounts"], 1)
        self.assertEqual(result["impact"], round(expected_impact, 1))

    def test_zero_day_window_does_not_fall_back_to_default(self):
        recent = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        self.add_feedback("recent", recent, "consumer", None, "acme")
        self.assertEqual(researcher.score(self.connection, days=0), [])


if __name__ == "__main__":
    unittest.main()
