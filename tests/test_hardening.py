import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.main import app
from backend.database.database import Base, get_db
from backend.database.models import Alert, CSE, Finding
from backend.analytics.pipeline import run_full_supervisory_analysis


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        app.dependency_overrides[get_db] = lambda: self.db
        self.credentials = patch.dict(os.environ, {
            "SATSA_SUPERVISOR_TOKEN": "supervisor-test",
            "SATSA_ADMIN_TOKEN": "admin-test",
        })
        self.credentials.start()
        self.client = TestClient(app, raise_server_exceptions=False)

    def tearDown(self):
        self.client.close()
        self.credentials.stop()
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def test_upload_requires_auth_and_persists_alert(self):
        csv = "alert_id,cse_id,asset_id,timestamp,severity,category,source\nA1,C1,AS1,2026-06-01,Critical,Lateral Movement,EDR\n"
        files = {"file": ("alerts.csv", csv, "text/csv")}
        self.assertEqual(self.client.post("/api/upload", files=files).status_code, 401)
        response = self.client.post("/api/upload", files=files,
                                    headers={"Authorization": "Bearer supervisor-test"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.db.query(Alert).count(), 1)

    def test_analysis_preserves_review(self):
        self.db.add(CSE(cse_id="C1", cse_name="C1", sector="Power", criticality="Level 1", reporting_period="Q3"))
        self.db.commit()
        finding = Finding(finding_id="historic", cse_id="C1", finding_type="Negative Space",
                          severity="High", title="Historical finding", description="Previously reviewed",
                          evidence_json="[]", metrics_json="{}", recommended_actions_json="[]",
                          review_status="Confirmed", supervisor_notes="Reviewed by supervisor")
        self.db.add(finding)
        self.db.commit()
        run_full_supervisory_analysis(self.db)
        self.db.refresh(finding)
        self.assertEqual(finding.review_status, "Confirmed")
        self.assertEqual(finding.supervisor_notes, "Reviewed by supervisor")

    def test_report_escapes_entity_name(self):
        self.db.add(CSE(cse_id="C1", cse_name="<script>alert(1)</script>", sector="Power", criticality="Level 1", reporting_period="Q3"))
        self.db.commit()
        response = self.client.get("/api/reports/executive")
        self.assertEqual(response.status_code, 200)
        self.assertIn("&lt;script&gt;", response.text)
        self.assertNotIn("<script>alert(1)</script>", response.text)


if __name__ == "__main__":
    unittest.main()
