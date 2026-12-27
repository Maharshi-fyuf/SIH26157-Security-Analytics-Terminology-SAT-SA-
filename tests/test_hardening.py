import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.main import app
from backend.database.database import Base, get_db
from backend.database.models import Alert, CSE, Finding, GroundTruth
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

    def seed_validation_findings(self):
        self.db.add(CSE(cse_id="SYNTH-1", cse_name="Synthetic entity", sector="Power",
                        criticality="Level 1", reporting_period="Q3"))
        self.db.commit()
        for finding_id, category, active in (
            ("active-1", "telemetry_gap", True),
            ("active-duplicate", "telemetry_gap", True),
            ("inactive-1", "retired_category", False),
        ):
            self.db.add(Finding(
                finding_id=finding_id, cse_id="SYNTH-1", finding_type="Negative Space",
                rule_category=category, active=active, severity="High",
                title="Synthetic finding", description="Fixture only",
                evidence_json="[]", metrics_json="{}", recommended_actions_json="[]",
            ))
        self.db.commit()

    def validation_response(self):
        response = self.client.get("/api/validation")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_validation_discloses_predictions_when_no_labels_exist(self):
        self.seed_validation_findings()
        result = self.validation_response()
        self.assertIsNone(result["overall"])
        self.assertEqual(result["evaluations"], [])
        self.assertIn("No ground truth", result["note"])
        self.assertEqual(result["evaluation_scope"], {
            "labeled_pair_count": 0,
            "predicted_pair_count": 1,
            "evaluated_predicted_pair_count": 0,
            "unlabeled_predicted_pair_count": 1,
            "prediction_label_coverage": 0.0,
        })

    def test_validation_coverage_changes_after_adding_a_label(self):
        result = self.validation_response()
        self.assertIsNone(result["overall"])
        self.assertEqual(result["evaluation_scope"], {
            "labeled_pair_count": 0,
            "predicted_pair_count": 0,
            "evaluated_predicted_pair_count": 0,
            "unlabeled_predicted_pair_count": 0,
            "prediction_label_coverage": None,
        })

        self.seed_validation_findings()
        self.db.add(GroundTruth(
            ground_truth_id="label-1", cse_id="SYNTH-1", finding_type="Negative Space",
            rule_category="telemetry_gap", title="Synthetic label", expected_flag=True,
            rationale="Fixture only",
        ))
        self.db.commit()
        result = self.validation_response()
        self.assertEqual(result["overall"]["true_positives"], 1)
        self.assertEqual(result["overall"]["false_positives"], 0)
        self.assertEqual(result["evaluation_scope"], {
            "labeled_pair_count": 1,
            "predicted_pair_count": 1,
            "evaluated_predicted_pair_count": 1,
            "unlabeled_predicted_pair_count": 0,
            "prediction_label_coverage": 1.0,
        })

    def test_report_escapes_entity_name(self):
        self.db.add(CSE(cse_id="C1", cse_name="<script>alert(1)</script>", sector="Power", criticality="Level 1", reporting_period="Q3"))
        self.db.commit()
        response = self.client.get("/api/reports/executive")
        self.assertEqual(response.status_code, 200)
        self.assertIn("&lt;script&gt;", response.text)
        self.assertNotIn("<script>alert(1)</script>", response.text)


if __name__ == "__main__":
    unittest.main()
