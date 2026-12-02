import io
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import config
import db
import ingest
import pipeline
import requests


REGISTRY = {
    "accounts": {"acme": {"segment": "enterprise", "arr": 48000.0}},
    "external_ids": {
        ("zendesk", "org-1"): "acme",
        ("zendesk", "org-2"): "acme",
        ("intercom", "company-1"): "acme",
        ("intercom", "company-2"): "acme",
    },
    "email_domains": {},
}


def api_response(payload):
    response = Mock()
    response.json.return_value = payload
    response.headers = {}
    response.raise_for_status.return_value = None
    return response


class IngestPaginationTests(unittest.TestCase):
    def test_zendesk_follows_next_page_url(self):
        first_page = api_response({
            "tickets": [{"id": 1, "requester_id": 11, "created_at": "2026-01-01T00:00:00Z"}],
            "users": [{"id": 11, "organization_id": "org-1"}],
            "end_of_stream": False,
            "next_page": "https://zendesk.example/page-2",
        })
        second_page = api_response({
            "tickets": [{"id": 2, "requester_id": 12, "created_at": "2026-01-02T00:00:00Z"}],
            "users": [{"id": 12, "organization_id": "org-2"}],
            "end_of_stream": True,
        })
        with patch.dict(os.environ, {
            "ZENDESK_URL": "https://zendesk.example",
            "ZENDESK_EMAIL": "agent@example",
            "ZENDESK_TOKEN": "token",
        }), patch("requests.get", side_effect=[first_page, second_page]) as get:
            records = list(ingest.zendesk(0, registry=REGISTRY))

        self.assertEqual([record["ext_id"] for record in records], ["1", "2"])
        self.assertEqual([record["account_key"] for record in records], ["acme", "acme"])
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args_list[1].args[0], "https://zendesk.example/page-2")
        self.assertIsNone(get.call_args_list[1].kwargs["params"])

    def test_zendesk_empty_final_page_terminates_and_missing_token_fails(self):
        first_page = api_response({
            "tickets": [{"id": 1, "requester_id": 11, "created_at": "2026-01-01T00:00:00Z"}],
            "users": [{"id": 11, "organization_id": "org-1"}],
            "end_of_stream": False,
            "next_page": "https://zendesk.example/page-2",
        })
        empty_page = api_response({"tickets": [], "users": [], "end_of_stream": True})
        with patch.dict(os.environ, {
            "ZENDESK_URL": "https://zendesk.example",
            "ZENDESK_EMAIL": "agent@example",
            "ZENDESK_TOKEN": "token",
        }), patch("requests.get", side_effect=[first_page, empty_page]) as get:
            records = list(ingest.zendesk(0, registry=REGISTRY))
        self.assertEqual([record["ext_id"] for record in records], ["1"])
        self.assertEqual(get.call_count, 2)

        missing_token = api_response({"tickets": [], "users": [], "end_of_stream": False})
        with patch.dict(os.environ, {
            "ZENDESK_URL": "https://zendesk.example",
            "ZENDESK_EMAIL": "agent@example",
            "ZENDESK_TOKEN": "token",
        }), patch("requests.get", return_value=missing_token):
            with self.assertRaisesRegex(RuntimeError, "missing next_page"):
                list(ingest.zendesk(0, registry=REGISTRY))

    def test_zendesk_rejects_next_page_on_an_untrusted_origin(self):
        response = api_response({
            "tickets": [],
            "users": [],
            "end_of_stream": False,
            "next_page": "https://attacker.example/collect",
        })
        with patch.dict(os.environ, {
            "ZENDESK_URL": "https://zendesk.example",
            "ZENDESK_EMAIL": "agent@example",
            "ZENDESK_TOKEN": "token",
        }), patch("requests.get", return_value=response) as get:
            with self.assertRaisesRegex(RuntimeError, "does not match the configured API origin"):
                list(ingest.zendesk(0, registry=REGISTRY))
        get.assert_called_once()

    def test_pagination_limits_unique_cursor_chains(self):
        requests_made = []

        def endless_page(url, **kwargs):
            requests_made.append(url)
            return api_response({
                "tickets": [],
                "users": [],
                "end_of_stream": False,
                "next_page": f"https://zendesk.example/page/{len(requests_made)}",
            })

        with patch.dict(os.environ, {
            "ZENDESK_URL": "https://zendesk.example",
            "ZENDESK_EMAIL": "agent@example",
            "ZENDESK_TOKEN": "token",
        }), patch("requests.get", side_effect=endless_page):
            with self.assertRaisesRegex(RuntimeError, "pagination exceeded"):
                list(ingest.zendesk(0, registry=REGISTRY))
        self.assertEqual(len(requests_made), ingest.MAX_INGEST_PAGES)

    def test_invalid_connector_payload_shapes_fail_explicitly(self):
        with patch.dict(os.environ, {
            "ZENDESK_URL": "https://zendesk.example",
            "ZENDESK_EMAIL": "agent@example",
            "ZENDESK_TOKEN": "token",
        }), patch("requests.get", return_value=api_response({"users": [], "end_of_stream": True})):
            with self.assertRaisesRegex(ValueError, "tickets and users lists"):
                list(ingest.zendesk(0, registry=REGISTRY))

        with patch.dict(os.environ, {"INTERCOM_TOKEN": "token"}), patch(
            "requests.post", return_value=api_response({"conversations": []})
        ):
            with self.assertRaisesRegex(ValueError, "pages.next"):
                list(ingest.intercom(0, registry=REGISTRY))

        with patch.dict(os.environ, {"APPSTORE_APP_ID": "123"}), patch(
            "requests.get", return_value=api_response({"feed": {}})
        ):
            with self.assertRaisesRegex(ValueError, "feed.entry list"):
                list(ingest.appstore(0))

    def test_intercom_follows_starting_after_cursor(self):
        first_page = api_response({
            "conversations": [{
                "id": "conversation-1",
                "created_at": 1,
                "company_id": "company-1",
                "source": {"author": {}},
            }],
            "pages": {"next": {"starting_after": "cursor-2"}},
        })
        second_page = api_response({
            "conversations": [{
                "id": "conversation-2",
                "created_at": 2,
                "company_id": "company-2",
                "source": {"author": {}},
            }],
            "pages": {"next": None},
        })
        with patch.dict(os.environ, {"INTERCOM_TOKEN": "token"}), \
                patch("requests.post", side_effect=[first_page, second_page]) as post:
            records = list(ingest.intercom(0, registry=REGISTRY))

        self.assertEqual([record["ext_id"] for record in records], ["conversation-1", "conversation-2"])
        self.assertEqual([record["account_key"] for record in records], ["acme", "acme"])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].args[0], "https://api.intercom.io/conversations/search")
        self.assertEqual(post.call_args_list[0].kwargs["json"]["query"]["value"][0], {
            "field": "created_at", "operator": ">", "value": -1,
        })
        self.assertEqual(post.call_args_list[1].kwargs["json"]["pagination"], {
            "per_page": 150, "starting_after": "cursor-2",
        })

    def test_appstore_excludes_reviews_before_since_epoch(self):
        since_epoch = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
        entries = [{"id": {"label": "metadata"}, "title": {"label": "App name"}}]
        for review_id, updated in [
            ("old", "2025-12-31T23:59:59Z"),
            ("boundary", "2026-01-01T00:00:00Z"),
            ("offset-boundary", "2026-01-01T03:00:00+03:00"),
            ("new", "2026-01-01T00:00:01Z"),
        ]:
            entries.append({
                "id": {"label": review_id},
                "updated": {"label": updated},
                "title": {"label": "Review title"},
                "content": {"label": "Review content"},
            })
        page_one = api_response({"feed": {"entry": entries[:2]}})
        page_two = api_response({"feed": {"entry": entries[2:]}})
        empty_page = api_response({"feed": {"entry": []}})
        with patch.dict(os.environ, {"APPSTORE_APP_ID": "123"}), \
                patch("requests.get", side_effect=[page_one, page_two, empty_page]) as get:
            records = list(ingest.appstore(since_epoch))

        self.assertEqual(
            [record["ext_id"] for record in records],
            ["boundary", "offset-boundary", "new"],
        )
        self.assertEqual(records[1]["created_at"], "2026-01-01T00:00:00Z")
        self.assertEqual(get.call_count, 3)
        self.assertEqual([call.kwargs["params"] for call in get.call_args_list], [
            {"page": 1}, {"page": 2}, {"page": 3},
        ])

    def test_appstore_rejects_missing_or_malformed_review_timestamps(self):
        invalid_reviews = [
            {"id": {"label": "missing"}, "title": {"label": "Title"}, "content": {"label": "Body"}},
            {
                "id": {"label": "malformed"},
                "updated": {"label": "not-a-timestamp"},
                "title": {"label": "Title"},
                "content": {"label": "Body"},
            },
            {
                "id": {"label": "non-text-timestamp"},
                "updated": {"label": 1767225600},
                "title": {"label": "Title"},
                "content": {"label": "Body"},
            },
        ]
        for review in invalid_reviews:
            response = api_response({"feed": {"entry": [
                {"id": {"label": "metadata"}, "title": {"label": "App name"}},
                review,
            ]}})
            with self.subTest(review=review["id"]["label"]), \
                    patch.dict(os.environ, {"APPSTORE_APP_ID": "123"}), \
                    patch("requests.get", return_value=response):
                with self.assertRaisesRegex(ValueError, "missing or invalid updated timestamp"):
                    list(ingest.appstore(0))

    def test_appstore_naive_timestamps_are_interpreted_as_utc(self):
        response = api_response({"feed": {"entry": [
            {"id": {"label": "metadata"}, "title": {"label": "App name"}},
            {
                "id": {"label": "review"},
                "updated": {"label": "2026-01-01T00:00:00"},
                "title": {"label": "Title"},
                "content": {"label": "Body"},
            },
        ]}})
        since_epoch = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
        with patch.dict(os.environ, {"APPSTORE_APP_ID": "123"}), \
                patch("requests.get", side_effect=[response, api_response({"feed": {"entry": []}})]):
            records = list(ingest.appstore(since_epoch))
        self.assertEqual([record["ext_id"] for record in records], ["review"])

    def test_ingestion_timestamp_parser_rejects_invalid_and_out_of_range_values(self):
        self.assertEqual(
            ingest._normalize_timestamp(
                "2026-01-01T03:00:00+03:00", "fixture", "offset"
            ),
            "2026-01-01T00:00:00Z",
        )
        self.assertEqual(
            ingest._normalize_timestamp(
                "2026-01-01T00:00:00Z", "fixture", "utc"
            ),
            "2026-01-01T00:00:00Z",
        )
        for value in ["not-a-timestamp", None, "", "10000-01-01T00:00:00Z"]:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "created_at timestamp"):
                    ingest._normalize_timestamp(value, "fixture", "invalid")

    def test_intercom_includes_exact_since_boundary_and_rejects_out_of_range_epochs(self):
        response = api_response({
            "conversations": [
                {"id": "old", "created_at": 99, "source": {"author": {}}},
                {"id": "boundary", "created_at": 100, "source": {"author": {}}},
                {"id": "new", "created_at": 101, "source": {"author": {}}},
            ],
            "pages": {"next": None},
        })
        with patch.dict(os.environ, {"INTERCOM_TOKEN": "token"}), \
                patch("requests.post", return_value=response):
            records = list(ingest.intercom(100, registry=REGISTRY))
        self.assertEqual([record["ext_id"] for record in records], ["boundary", "new"])

        invalid = api_response({
            "conversations": [{"id": "bad-date", "created_at": 10**100, "source": {"author": {}}}],
            "pages": {"next": None},
        })
        with patch.dict(os.environ, {"INTERCOM_TOKEN": "token"}), \
                patch("requests.post", return_value=invalid):
            with self.assertRaisesRegex(ValueError, "out-of-range"):
                list(ingest.intercom(0, registry=REGISTRY))

    def test_repeated_api_pagination_cursor_is_rejected(self):
        response = api_response({
            "conversations": [],
            "pages": {"next": {"starting_after": "same-cursor"}},
        })
        with patch.dict(os.environ, {"INTERCOM_TOKEN": "token"}), \
                patch("requests.post", return_value=response) as post:
            with self.assertRaisesRegex(RuntimeError, "repeated cursor"):
                list(ingest.intercom(0, registry=REGISTRY))
        self.assertEqual(post.call_count, 2)

    def test_get_retries_rate_limit_and_server_errors_with_bounded_backoff(self):
        rate_limited = api_response({})
        rate_limited.status_code = 429
        rate_limited.headers = {"Retry-After": "0"}
        server_error = api_response({})
        server_error.status_code = 500
        successful = api_response({})
        successful.status_code = 200
        with patch("requests.get", side_effect=[rate_limited, server_error, successful]) as get, \
                patch("ingest.time.sleep") as sleep, \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertIs(ingest._request("get", "https://example.test"), successful)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        sleep.assert_any_call(0.0)
        self.assertIn("HTTP 429", output.getvalue())
        self.assertIn("HTTP 500", output.getvalue())

    def test_get_retries_timeouts_but_not_permanent_client_errors(self):
        successful = api_response({})
        successful.status_code = 200
        with patch("requests.get", side_effect=[requests.Timeout(), successful]) as get, \
                patch("ingest.time.sleep"):
            self.assertIs(ingest._request("get", "https://example.test"), successful)
        self.assertEqual(get.call_count, 2)

        permanent_error = api_response({})
        permanent_error.status_code = 400
        permanent_error.raise_for_status.side_effect = requests.HTTPError("bad request")
        with patch("requests.get", return_value=permanent_error) as get:
            with self.assertRaises(requests.HTTPError):
                ingest._request("get", "https://example.test")
        get.assert_called_once()

    def test_transient_api_failure_stops_after_max_attempts(self):
        server_error = api_response({})
        server_error.status_code = 500
        with patch("requests.get", return_value=server_error) as get, \
                patch("ingest.time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "failed after 3 attempts"):
                ingest._request("get", "https://example.test")
        self.assertEqual(get.call_count, ingest.HTTP_MAX_ATTEMPTS)

    def test_rate_limit_exhaustion_marks_connector_ingestion_incomplete(self):
        rate_limited = api_response({})
        rate_limited.status_code = 429
        rate_limited.headers = {"Retry-After": "0"}
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(config, "DB_PATH", os.path.join(temp_dir, "discovery.db")), \
                    patch.object(ingest, "_accounts", return_value=REGISTRY), \
                    patch.dict(os.environ, {"APPSTORE_APP_ID": "123"}), \
                    patch("requests.get", return_value=rate_limited) as get, \
                    patch("ingest.time.sleep") as sleep, \
                    patch("sys.stdout", new_callable=io.StringIO) as output:
                result = ingest.run(sources=["appstore"])

        self.assertEqual(get.call_count, ingest.HTTP_MAX_ATTEMPTS)
        self.assertEqual(sleep.call_count, ingest.HTTP_MAX_ATTEMPTS - 1)
        self.assertFalse(result["complete"])
        self.assertEqual(result["failed_sources"], ["appstore"])
        self.assertIn("HTTP 429", output.getvalue())
        self.assertIn(f"failed after {ingest.HTTP_MAX_ATTEMPTS} attempts", output.getvalue())

    def test_connection_failure_retries_and_reports_recovery(self):
        successful = api_response({})
        successful.status_code = 200
        with patch("requests.get", side_effect=[requests.ConnectionError(), successful]) as get, \
                patch("ingest.time.sleep"), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            response = ingest._request("get", "https://example.test")

        self.assertIs(response, successful)
        self.assertEqual(get.call_count, 2)
        self.assertIn("ConnectionError", output.getvalue())
        self.assertIn("retry 2/3", output.getvalue())

    def test_malformed_json_and_unexpected_response_types_fail_explicitly(self):
        malformed = api_response({})
        malformed.json.side_effect = ValueError("invalid JSON")
        with patch.dict(os.environ, {"APPSTORE_APP_ID": "123"}), \
                patch("requests.get", return_value=malformed):
            with self.assertRaisesRegex(ValueError, "malformed JSON"):
                list(ingest.appstore(0))

        unexpected = api_response([])
        with patch.dict(os.environ, {
            "ZENDESK_URL": "https://zendesk.example",
            "ZENDESK_EMAIL": "agent@example",
            "ZENDESK_TOKEN": "token",
        }), patch("requests.get", return_value=unexpected):
            with self.assertRaisesRegex(ValueError, "JSON object"):
                list(ingest.zendesk(0, registry=REGISTRY))

    def test_empty_successful_intercom_response_is_not_a_failure(self):
        response = api_response({"conversations": [], "pages": {"next": None}})
        with patch.dict(os.environ, {"INTERCOM_TOKEN": "token"}), \
                patch("requests.post", return_value=response) as post:
            self.assertEqual(list(ingest.intercom(0, registry=REGISTRY)), [])
        post.assert_called_once()

    def test_partial_pagination_failure_is_reported_and_source_records_rollback(self):
        first_page = api_response({
            "tickets": [{
                "id": 1,
                "requester_id": 11,
                "created_at": "2026-01-01T00:00:00Z",
                "subject": "Ticket subject",
                "description": "A sufficiently long ticket description",
            }],
            "users": [],
            "end_of_stream": False,
            "next_page": "https://zendesk.example/page-2",
        })
        failed_page = api_response({})
        failed_page.status_code = 500
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = os.path.join(temp_dir, "discovery.db")
            with patch.object(config, "DB_PATH", database_path), \
                    patch.object(ingest, "_accounts", return_value=REGISTRY), \
                    patch.dict(os.environ, {
                        "ZENDESK_URL": "https://zendesk.example",
                        "ZENDESK_EMAIL": "agent@example",
                        "ZENDESK_TOKEN": "token",
                    }), \
                    patch("requests.get", side_effect=[first_page] + [failed_page] * ingest.HTTP_MAX_ATTEMPTS) as get, \
                    patch("ingest.time.sleep"), \
                    patch("sys.stdout", new_callable=io.StringIO) as output:
                result = ingest.run(sources=["zendesk"])
                connection = db.conn()
                count = connection.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
                connection.close()

        self.assertFalse(result["complete"])
        self.assertEqual(result["failed_sources"], ["zendesk"])
        self.assertEqual(result["incomplete_sources"], ["zendesk"])
        self.assertEqual(count, 0)
        self.assertEqual(get.call_count, 1 + ingest.HTTP_MAX_ATTEMPTS)
        self.assertIn("HTTP 500", output.getvalue())

    def test_pipeline_ingest_exits_nonzero_for_incomplete_ingestion(self):
        with patch("pipeline.ingest.run", return_value={"complete": False}):
            with self.assertRaises(SystemExit) as raised:
                pipeline.cmd_ingest(["zendesk"], 1)
        self.assertEqual(raised.exception.code, 1)

    def run_pipeline_cli(self, ingest_stub):
        script = (
            "import ingest, runpy, sys\n"
            f"{ingest_stub}\n"
            "sys.argv = ['pipeline.py', 'ingest', '--sources', 'notes']\n"
            "runpy.run_path('pipeline.py', run_name='__main__')\n"
        )
        return subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_pipeline_cli_success_exits_zero_without_stderr(self):
        process = self.run_pipeline_cli(
            "ingest.run = lambda *args, **kwargs: {'complete': True}"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, "")

    def test_pipeline_cli_incomplete_exits_one_without_success_output(self):
        process = self.run_pipeline_cli(
            "ingest.run = lambda *args, **kwargs: {'complete': False}"
        )
        self.assertEqual(process.returncode, 1)
        self.assertEqual(process.stdout, "")
        self.assertEqual(process.stderr, "")

    def test_pipeline_cli_unexpected_exception_exits_nonzero_with_traceback(self):
        process = self.run_pipeline_cli(
            "def fail(*args, **kwargs):\n"
            "    raise RuntimeError('simulated ingestion failure')\n"
            "ingest.run = fail"
        )
        self.assertEqual(process.returncode, 1)
        self.assertNotIn("ONAYA HAZIR", process.stdout)
        self.assertIn("RuntimeError: simulated ingestion failure", process.stderr)


if __name__ == "__main__":
    unittest.main()
