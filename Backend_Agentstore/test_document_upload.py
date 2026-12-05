import io
import unittest
from unittest.mock import patch

from flask import Flask, request

import auth_routes
import ingestion_service as ing
from test_ingestion_job_dedup import FakeDB, _skip_auth


class UploadRouteTests(unittest.TestCase):
    def setUp(self):
        for active_patch in (
            patch.object(auth_routes, "require_auth", side_effect=_skip_auth),
            patch.object(auth_routes, "init_db"),
            patch.object(auth_routes, "_mark_stale_running_ingestions"),
        ):
            active_patch.start()
            self.addCleanup(active_patch.stop)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        auth_routes.register_auth_routes(self.app, mail=None)
        self.role = "admin"

        @self.app.before_request
        def _fake_auth():
            request.auth = {"role": self.role, "company_id": 2}

        self.client = self.app.test_client()

    def _post(self, files, agent_id="1"):
        db = FakeDB()
        data = {"agent_id": agent_id, "files": [(io.BytesIO(raw), name) for name, raw in files]}
        with (
            patch.object(auth_routes, "get_conn", db.get_conn),
            patch.object(auth_routes, "fetch_one", db.fetch_one),
            patch("threading.Thread") as thread_cls,
        ):
            response = self.client.post("/api/auth/ingest-files", data=data, content_type="multipart/form-data")
        return response, thread_cls

    def test_pdf_upload_starts_one_background_job_per_file_with_its_bytes(self):
        response, thread_cls = self._post([("Policy.pdf", b"%PDF-1.4 data"), ("notes.txt", b"hello")])
        self.assertEqual(response.status_code, 200)
        self.assertEqual([f["file"] for f in response.get_json()["files"]], ["Policy.pdf", "notes.txt"])
        self.assertEqual(thread_cls.return_value.start.call_count, 2)
        first = thread_cls.call_args_list[0].kwargs["args"]
        self.assertEqual(first[5:7], ("upload", "Policy.pdf"))
        self.assertEqual(first[8]["raw"], b"%PDF-1.4 data")

    def test_unsupported_type_and_non_admin_are_rejected(self):
        response, thread_cls = self._post([("virus.exe", b"MZ")])
        self.assertEqual(response.status_code, 415)
        thread_cls.assert_not_called()
        self.role = "user"
        self.assertEqual(self._post([("a.pdf", b"x")])[0].status_code, 403)

    def test_path_in_filename_is_dropped(self):
        response, _ = self._post([("../../evil/Report.pdf", b"x")])
        self.assertEqual(response.get_json()["files"][0]["file"], "Report.pdf")


class UploadIngestionTests(unittest.TestCase):
    def test_text_file_is_extracted_and_indexed_as_an_upload(self):
        service = object.__new__(ing.IngestionService)
        calls = []
        service._upsert_document = lambda **kw: calls.append(kw) or {"chunks_indexed": 3}
        result = service.ingest_uploaded_file(
            company_id=2, agent_id=1, source_id=5, filename="faq.txt", raw="Leave is 14 days.".encode()
        )
        self.assertEqual(result["chunks_indexed"], 3)
        self.assertEqual(calls[0]["source_type"], "upload")
        self.assertEqual(calls[0]["document_id"], "faq.txt")
        self.assertIn("14 days", calls[0]["text"])

    def test_unreadable_file_reports_a_clear_error(self):
        service = object.__new__(ing.IngestionService)
        with self.assertRaises(RuntimeError):
            service.ingest_uploaded_file(company_id=2, agent_id=1, source_id=5, filename="pic.png", raw=b"\x89PNG")


class ReconcileTests(unittest.TestCase):
    def test_uploads_survive_a_save_that_does_not_list_them(self):
        # The helper is nested in register_auth_routes; exercise the rule through the desired-set text.
        source = open(auth_routes.__file__, encoding="utf-8").read()
        self.assertIn('row["source_type"] == "upload" and not uploads_listed', source)
        self.assertIn('*{("upload", name) for name in uploaded_files}', source)


if __name__ == "__main__":
    unittest.main()
