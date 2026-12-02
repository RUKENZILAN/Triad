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
            "end_of_stream": True,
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
            "pages": {"next": None},
        }
        with patch.dict(os.environ, {"INTERCOM_TOKEN": "token"}), patch("requests.post", return_value=response) as get:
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

    def test_ingestion_is_idempotent_for_duplicate_records_and_repeated_runs(self):
        record = {
            "source": "fixture",
            "ext_id": "same-id",
            "created_at": "2026-01-01T00:00:00Z",
            "text": "A sufficiently long sample feedback record",
            "account_id": "acme",
        }
        with open("data/sample_feedback.jsonl", "w", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n" + json.dumps(record) + "\n")

        with patch.object(config, "DB_PATH", "data/discovery.db"), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            ingest.run(sources=["sample"])
            ingest.run(sources=["sample"])
            connection = db.conn()
            count = connection.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
            connection.close()

        self.assertEqual(count, 1)
        self.assertIn("1 yeni kayıt", output.getvalue())
        self.assertIn("0 yeni kayıt", output.getvalue())

    def test_canonical_record_identity_normalizes_source_and_rejects_malformed_ids(self):
        self.assertEqual(
            ingest._canonical_record_identity(" Zendesk ", " 17 "),
            ("zendesk", "17"),
        )
        self.assertEqual(
            ingest._canonical_record_identity("Intercom", 17),
            ("intercom", "17"),
        )
        for source, external_id in [
            ("", "id"),
            (None, "id"),
            ("   ", "id"),
            ("bad source", "id"),
            ("fixture", None),
            ("fixture", ""),
            ("fixture", "   "),
            ("fixture", True),
            ("fixture", 1.5),
            ("fixture", ["id"]),
            ("fixture", "bad\nid"),
        ]:
            with self.subTest(source=source, external_id=external_id):
                with self.assertRaises(ValueError):
                    ingest._canonical_record_identity(source, external_id)

    def test_sample_deduplicates_by_normalized_source_and_id(self):
        records = [
            {
                "source": " Zendesk ",
                "ext_id": " 17 ",
                "external_id": " 17 ",
                "created_at": "2026-01-01T00:00:00Z",
                "text": "First record with a stable source identity",
            },
            {
                "source": "zendesk",
                "ext_id": "17",
                "external_id": "17",
                "created_at": "2026-01-01T00:00:00Z",
                "text": "Duplicate record with the normalized identity",
            },
            {
                "source": "intercom",
                "ext_id": 17,
                "created_at": "2026-01-01T00:00:00Z",
                "text": "Overlapping external ID from another system",
            },
            {
                "source": "fixture",
                "ext_id": "no-account",
                "created_at": "2026-01-01T00:00:00Z",
                "text": "Record with no optional account identity fields",
            },
        ]
        with open("data/sample_feedback.jsonl", "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(record) for record in records))

        with patch.object(config, "DB_PATH", "data/discovery.db"):
            result = ingest.run(sources=["sample"])
            connection = db.conn()
            stored = connection.execute(
                "SELECT source,ext_id,account_key FROM feedback ORDER BY source,ext_id"
            ).fetchall()
            connection.close()

        self.assertTrue(result["complete"])
        self.assertEqual(result["added"], 3)
        self.assertEqual(
            [(row["source"], row["ext_id"]) for row in stored],
            [("fixture", "no-account"), ("intercom", "17"), ("zendesk", "17")],
        )
        self.assertEqual(
            {row["source"]: row["account_key"] for row in stored},
            {"fixture": None, "intercom": None, "zendesk": "acme"},
        )

    def test_sample_quarantines_bad_ids_and_preserves_valid_idempotent_records(self):
        records = [
            {
                "source": "fixture",
                "ext_id": ext_id,
                "created_at": "2026-01-01T00:00:00Z",
                "text": f"Feedback for invalid identity {index}",
            }
            for index, ext_id in enumerate([None, "", "   ", True, 1.5])
        ]
        records.append({
            "source": "fixture",
            "ext_id": "valid",
            "created_at": "2026-01-01T00:00:00Z",
            "text": "A valid record remains eligible for insertion",
        })
        with open("data/sample_feedback.jsonl", "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(record) for record in records))

        with patch.object(config, "DB_PATH", "data/discovery.db"), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            first = ingest.run(sources=["sample"])
            second = ingest.run(sources=["sample"])
            connection = db.conn()
            rows = connection.execute("SELECT source,ext_id FROM feedback").fetchall()
            connection.close()

        self.assertEqual(first["rejected_records"], 5)
        self.assertEqual(first["incomplete_sources"], ["sample"])
        self.assertFalse(first["complete"])
        self.assertEqual(second["added"], 0)
        self.assertEqual([(row["source"], row["ext_id"]) for row in rows], [("fixture", "valid")])
        self.assertIn("quarantined", output.getvalue())

    def test_sample_quarantines_invalid_timestamps_without_losing_valid_records(self):
        records = [
            {
                "source": "fixture",
                "ext_id": f"invalid-date-{index}",
                "created_at": timestamp,
                "text": "Feedback with a timestamp that must be validated",
            }
            for index, timestamp in enumerate([
                "not-a-timestamp",
                None,
                "10000-01-01T00:00:00Z",
            ])
        ]
        records.append({
            "source": "fixture",
            "ext_id": "valid-date",
            "created_at": "2026-01-01T03:00:00+03:00",
            "text": "Feedback with a valid timezone-aware timestamp",
        })
        with open("data/sample_feedback.jsonl", "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(record) for record in records))

        with patch.object(config, "DB_PATH", "data/discovery.db"), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            result = ingest.run(sources=["sample"])
            connection = db.conn()
            rows = connection.execute(
                "SELECT ext_id,created_at FROM feedback"
            ).fetchall()
            connection.close()

        self.assertEqual(result["rejected_records"], 3)
        self.assertFalse(result["complete"])
        self.assertEqual(
            [(row["ext_id"], row["created_at"]) for row in rows],
            [("valid-date", "2026-01-01T00:00:00Z")],
        )
        self.assertIn("missing or invalid created_at timestamp", output.getvalue())

    def test_sqlite_unique_identity_ignores_a_repeated_valid_source_id(self):
        record = (
            "fixture",
            "stable-id",
            "2026-01-01T00:00:00Z",
            "A record with a stable source-qualified identity",
        )
        with patch.object(config, "DB_PATH", "data/identity.db"):
            connection = db.conn()
            first = connection.execute(
                "INSERT OR IGNORE INTO feedback(source,ext_id,created_at,text) VALUES(?,?,?,?)",
                record,
            )
            duplicate = connection.execute(
                "INSERT OR IGNORE INTO feedback(source,ext_id,created_at,text) VALUES(?,?,?,?)",
                record,
            )
            count = connection.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
            connection.close()

        self.assertEqual(first.rowcount, 1)
        self.assertEqual(duplicate.rowcount, 0)
        self.assertEqual(count, 1)

    def test_sqlite_unique_constraint_allows_multiple_null_identity_pairs(self):
        with patch.object(config, "DB_PATH", "data/null-identity.db"):
            connection = db.conn()
            connection.execute(
                "INSERT INTO feedback(source,ext_id,created_at,text) VALUES(NULL,NULL,?,?)",
                ("2026-01-01T00:00:00Z", "First row bypassing identity validation"),
            )
            connection.execute(
                "INSERT INTO feedback(source,ext_id,created_at,text) VALUES(NULL,NULL,?,?)",
                ("2026-01-01T00:00:00Z", "Second row bypassing identity validation"),
            )
            count = connection.execute(
                "SELECT COUNT(*) FROM feedback WHERE source IS NULL AND ext_id IS NULL"
            ).fetchone()[0]
            connection.close()

        self.assertEqual(count, 2)

    def test_sqlite_allows_multiple_rows_when_identity_columns_are_omitted(self):
        with patch.object(config, "DB_PATH", "data/omitted-identity.db"):
            connection = db.conn()
            connection.execute(
                "INSERT INTO feedback(created_at,text) VALUES(?,?)",
                ("2026-01-01T00:00:00Z", "First row with omitted identity columns"),
            )
            connection.execute(
                "INSERT INTO feedback(created_at,text) VALUES(?,?)",
                ("2026-01-01T00:00:00Z", "Second row with omitted identity columns"),
            )
            count = connection.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
            connection.close()

        self.assertEqual(count, 2)

    def test_direct_sql_bypasses_malformed_identity_validation(self):
        with self.assertRaises(ValueError):
            ingest._canonical_record_identity("fixture", "   ")

        with patch.object(config, "DB_PATH", "data/direct-write.db"):
            connection = db.conn()
            connection.execute(
                "INSERT INTO feedback(source,ext_id,created_at,text) VALUES(?,?,?,?)",
                ("fixture", "   ", "2026-01-01T00:00:00Z", "A malformed ID inserted directly"),
            )
            row = connection.execute(
                "SELECT source,ext_id FROM feedback"
            ).fetchone()
            connection.close()

        self.assertEqual((row["source"], row["ext_id"]), ("fixture", "   "))

    def test_sqlite_identity_is_source_scoped_for_overlapping_external_ids(self):
        with patch.object(config, "DB_PATH", "data/source-identity.db"):
            connection = db.conn()
            for source in ("zendesk", "intercom"):
                connection.execute(
                    "INSERT OR IGNORE INTO feedback(source,ext_id,created_at,text) VALUES(?,?,?,?)",
                    (
                        source,
                        "same-external-id",
                        "2026-01-01T00:00:00Z",
                        f"Record from {source} with a shared external ID",
                    ),
                )
            connection.execute(
                "INSERT OR IGNORE INTO feedback(source,ext_id,created_at,text) VALUES(?,?,?,?)",
                (
                    "zendesk",
                    "same-external-id",
                    "2026-01-02T00:00:00Z",
                    "Repeated Zendesk record with the same identity",
                ),
            )
            rows = connection.execute(
                "SELECT source,ext_id FROM feedback ORDER BY source"
            ).fetchall()
            connection.close()

        self.assertEqual(
            [(row["source"], row["ext_id"]) for row in rows],
            [("intercom", "same-external-id"), ("zendesk", "same-external-id")],
        )

    def test_failed_source_is_rolled_back_and_reported_without_blocking_others(self):
        def partial_source(_, registry=None):
            yield {
                "source": "partial",
                "ext_id": "must-rollback",
                "created_at": "2026-01-01T00:00:00Z",
                "text": "This partial source record is long enough",
                "segment": "unknown",
                "arr": 0.0,
                "account_key": None,
            }
            raise RuntimeError("upstream unavailable")

        def healthy_source(_, registry=None):
            yield {
                "source": "healthy",
                "ext_id": "keep-this",
                "created_at": "2026-01-01T00:00:00Z",
                "text": "This healthy source record is long enough",
                "segment": "unknown",
                "arr": 0.0,
                "account_key": None,
            }

        with patch.object(config, "DB_PATH", "data/discovery.db"), \
                patch.dict(ingest.CONNECTORS, {"partial": partial_source, "healthy": healthy_source}), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            ingest.run(sources=["partial", "healthy"])
            connection = db.conn()
            rows = connection.execute("SELECT source,ext_id FROM feedback ORDER BY source").fetchall()
            connection.close()

        self.assertEqual([(row["source"], row["ext_id"]) for row in rows], [("healthy", "keep-this")])
        self.assertIn("1 kaynak başarısız: partial", output.getvalue())

    def test_unknown_connector_does_not_fall_back_to_sample(self):
        with patch.object(config, "DB_PATH", "data/discovery.db"), \
                patch("sys.stdout", new_callable=io.StringIO) as output, \
                patch.object(ingest, "sample") as sample_connector:
            ingest.run(sources=["typo"])
        sample_connector.assert_not_called()
        self.assertIn("bilinmeyen kaynak", output.getvalue())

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
