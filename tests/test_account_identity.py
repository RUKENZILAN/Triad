import csv
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import config
import db
import ingest


FIELDS = ["account_id", "segment", "arr", "identifier_type", "source", "identifier"]
REGISTRY_ROWS = [
    ["acme", "enterprise", "48000", "canonical_id", "*", "acme"],
    ["acme", "enterprise", "48000", "external_id", "zendesk", "17"],
    ["other", "smb", "9000", "external_id", "zendesk", "6"],
    ["acme", "enterprise", "48000", "email_domain", "*", "acme.example"],
    ["other", "smb", "9000", "canonical_id", "*", "other"],
    ["other", "smb", "9000", "external_id", "intercom", "17"],
    ["other", "smb", "9000", "email_domain", "*", "gmail.com"],
    ["acme", "enterprise", "48000", "external_id", "intercom", "company-99"],
]


class AccountIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.temp_dir.name)
        os.makedirs("data")
        self.write_registry(REGISTRY_ROWS)

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.temp_dir.cleanup()

    def write_registry(self, rows, fields=FIELDS):
        with open("data/accounts.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(fields)
            writer.writerows(rows)

    def test_explicit_canonical_id_has_highest_priority(self):
        self.assertEqual(
            ingest.enrich("person@gmail.com", "intercom", "17", "acme"),
            ("enterprise", 48000.0, "acme"),
        )

    def test_external_ids_are_qualified_by_source(self):
        self.assertEqual(
            ingest.enrich(source="zendesk", external_id="17"),
            ("enterprise", 48000.0, "acme"),
        )
        self.assertEqual(
            ingest.enrich(source="intercom", external_id="17"),
            ("smb", 9000.0, "other"),
        )
        self.assertEqual(
            ingest.enrich(source="zendesk", external_id="not-mapped"),
            ("unknown", 0.0, None),
        )

    def test_only_approved_email_domains_are_account_keys(self):
        self.assertEqual(
            ingest.enrich("person@ACME.EXAMPLE."),
            ("enterprise", 48000.0, "acme"),
        )
        self.assertEqual(
            ingest.enrich("person@gmail.com"),
            ("smb", 9000.0, "other"),
        )
        self.assertEqual(
            ingest.enrich("person@outlook.com"),
            ("unknown", 0.0, None),
        )
        self.assertEqual(ingest.enrich(None), ("unknown", 0.0, None))

    def test_connector_ids_are_passed_with_their_source(self):
        response = unittest.mock.Mock()
        response.json.return_value = {
            "tickets": [
                {"id": 42, "requester_id": 5, "created_at": "2026-01-01T00:00:00Z"},
                {"id": 43, "requester_id": 6, "created_at": "2026-01-01T00:00:00Z"},
                {"id": 44, "requester_id": 7, "created_at": "2026-01-01T00:00:00Z"},
            ],
            "users": [
                {"id": 5, "organization_id": 17, "email": "person@unapproved.example"},
                {"id": 6, "email": "person@unapproved.example"},
                {"id": 7, "email": "person@acme.example"},
            ],
        }
        response.raise_for_status.return_value = None
        with patch.dict(os.environ, {
            "ZENDESK_URL": "https://zendesk.example",
            "ZENDESK_EMAIL": "agent@example",
            "ZENDESK_TOKEN": "token",
        }), patch("requests.get", return_value=response) as get:
            records = list(ingest.zendesk(0))
        self.assertEqual([r["account_key"] for r in records], ["acme", None, "acme"])
        get.assert_called_once()

        response.json.return_value = {
            "conversations": [
                {
                    "id": "conversation-1",
                    "created_at": 1,
                    "source": {"author": {"id": "17", "email": "person@unapproved.example"}},
                },
                {
                    "id": "conversation-2",
                    "created_at": 1,
                    "company_id": "company-99",
                    "source": {"author": {"id": "17", "email": "person@unapproved.example"}},
                },
                {
                    "id": "conversation-3",
                    "created_at": 1,
                    "source": {"author": {"user_id": "17", "email": "person@acme.example"}},
                },
            ],
        }
        with patch.dict(os.environ, {"INTERCOM_TOKEN": "token"}), patch("requests.get", return_value=response) as get:
            records = list(ingest.intercom(0))
        self.assertEqual([r["account_key"] for r in records], [None, "acme", "acme"])
        get.assert_called_once()

    def test_sample_records_are_resolved_from_the_registry(self):
        records = [
            {
                "source": "zendesk",
                "ext_id": "valid",
                "created_at": "2026-01-01T00:00:00Z",
                "text": "Feedback with a registered canonical account",
                "account_id": "acme",
                "account_key": "untrusted-key",
                "segment": "consumer",
                "arr": 0,
            },
            {
                "source": "zendesk",
                "ext_id": "unknown",
                "created_at": "2026-01-01T00:00:00Z",
                "text": "Feedback with an unregistered identity",
                "account_id": "not-registered",
                "account_key": "acme",
                "email_domain": "acme.example",
                "email": "person@unapproved.example",
                "segment": "enterprise",
                "arr": 999999,
            },
        ]
        with open("data/sample_feedback.jsonl", "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(record) for record in records))

        normalized = list(ingest.sample(None))
        self.assertEqual(
            (normalized[0]["segment"], normalized[0]["arr"], normalized[0]["account_key"]),
            ("enterprise", 48000.0, "acme"),
        )
        self.assertEqual(
            (normalized[1]["segment"], normalized[1]["arr"], normalized[1]["account_key"]),
            ("unknown", 0.0, None),
        )

    def test_missing_registry_keeps_identities_unknown(self):
        os.remove("data/accounts.csv")
        self.assertEqual(ingest.enrich("person@acme.example", account_id="acme"), ("unknown", 0.0, None))
        with open("data/sample_feedback.jsonl", "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "source": "zendesk",
                "ext_id": "sample",
                "created_at": "2026-01-01T00:00:00Z",
                "text": "Sample feedback with an account key",
                "account_id": "acme",
                "account_key": "acme",
                "segment": "enterprise",
                "arr": 48000,
            }))
        record = next(ingest.sample(None))
        self.assertEqual(
            (record["segment"], record["arr"], record["account_key"]),
            ("unknown", 0.0, None),
        )

    def test_legacy_schema_is_rejected_with_migration_guidance(self):
        self.write_registry([["example.com", "enterprise", "100"]], ["domain", "segment", "arr"])
        with self.assertRaisesRegex(ValueError, "legacy.*never converted automatically"):
            ingest.enrich("person@example.com")

        with patch.object(ingest.db, "conn") as connect:
            with self.assertRaisesRegex(ValueError, "legacy"):
                ingest.run(sources=["notes"])
        connect.assert_not_called()

    def test_ingestion_keeps_existing_records_and_schema_unchanged(self):
        os.makedirs("data/notes")
        database_path = "data/discovery.db"
        with patch.object(config, "DB_PATH", database_path):
            connection = db.conn()
            connection.execute(
                "INSERT INTO feedback(source,ext_id,created_at,text,segment,arr,theme_key,account_key) "
                "VALUES(?,?,?,?,?,?,?,?)",
                ("zendesk", "old-1", "2026-01-01T00:00:00Z", "Historical feedback", "enterprise", 48000, "theme", "acme.example"),
            )
            connection.commit()
            before_columns = [row["name"] for row in connection.execute("PRAGMA table_info(feedback)")]
            before_record = tuple(connection.execute("SELECT * FROM feedback").fetchone())
            connection.close()

            with patch("sys.stdout", new_callable=io.StringIO):
                ingest.run(sources=["notes"])

            connection = db.conn()
            after_columns = [row["name"] for row in connection.execute("PRAGMA table_info(feedback)")]
            after_record = tuple(connection.execute("SELECT * FROM feedback").fetchone())
            connection.close()
        self.assertEqual(after_columns, before_columns)
        self.assertEqual(after_record, before_record)

    def test_invalid_headers_and_required_fields_are_rejected(self):
        self.write_registry(REGISTRY_ROWS, FIELDS[:-1])
        with self.assertRaisesRegex(ValueError, "must have exactly this header"):
            ingest.enrich()

        self.write_registry([["acme", "", "48000", "canonical_id", "*", "acme"]])
        with self.assertRaisesRegex(ValueError, "missing required field"):
            ingest.enrich()

    def test_invalid_segment_and_arr_are_rejected(self):
        for segment, arr, message in [
            ("large", "100", "invalid segment"),
            ("enterprise", "not-a-number", "ARR must"),
            ("enterprise", "-1", "ARR must"),
            ("enterprise", "nan", "ARR must"),
        ]:
            with self.subTest(segment=segment, arr=arr):
                self.write_registry([["acme", segment, arr, "canonical_id", "*", "acme"]])
                with self.assertRaisesRegex(ValueError, message):
                    ingest.enrich()

    def test_every_account_needs_one_canonical_record(self):
        self.write_registry([REGISTRY_ROWS[1]])
        with self.assertRaisesRegex(ValueError, "requires exactly one canonical_id"):
            ingest.enrich()

        self.write_registry([REGISTRY_ROWS[0], REGISTRY_ROWS[0]])
        with self.assertRaisesRegex(ValueError, "duplicates the canonical record"):
            ingest.enrich()

    def test_duplicate_conflicting_and_inconsistent_mappings_are_rejected(self):
        duplicate = [REGISTRY_ROWS[0], REGISTRY_ROWS[1], REGISTRY_ROWS[1]]
        self.write_registry(duplicate)
        with self.assertRaisesRegex(ValueError, "duplicates an identifier mapping"):
            ingest.enrich()

        conflict = [
            REGISTRY_ROWS[0],
            REGISTRY_ROWS[3],
            REGISTRY_ROWS[4],
            ["other", "smb", "9000", "email_domain", "*", "acme.example"],
        ]
        self.write_registry(conflict)
        with self.assertRaisesRegex(ValueError, "conflicts with an existing email_domain"):
            ingest.enrich()

        inconsistent = REGISTRY_ROWS[:2] + [
            ["acme", "smb", "48000", "email_domain", "*", "acme.example"],
        ]
        self.write_registry(inconsistent)
        with self.assertRaisesRegex(ValueError, "segment or ARR values that conflict"):
            ingest.enrich()

    def test_external_mapping_requires_a_specific_source(self):
        self.write_registry([
            REGISTRY_ROWS[0],
            ["acme", "enterprise", "48000", "external_id", "*", "17"],
        ])
        with self.assertRaisesRegex(ValueError, "require a specific source"):
            ingest.enrich()


if __name__ == "__main__":
    unittest.main()
