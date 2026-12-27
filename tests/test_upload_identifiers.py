import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.database.database import Base, get_db
from backend.database.models import Alert, Asset, AuditLog, CSE
from backend.main import app


class UploadIdentifierTests(unittest.TestCase):
    def test_csv_import_preserves_zero_prefixed_identifiers(self):
        with TemporaryDirectory(prefix="satsa-import-fixture-") as directory:
            database = Path(directory) / "fixture.sqlite"
            engine = create_engine(f"sqlite:///{database.as_posix()}")
            self.addCleanup(engine.dispose)
            Base.metadata.create_all(engine)

            def fixture_session():
                with Session(engine) as db:
                    yield db

            def persisted():
                # Read after the request closes, through a fresh database session.
                with Session(engine) as db:
                    return {
                        "alerts": [tuple(row) for row in db.execute(
                            select(Alert.alert_id, Alert.cse_id, Alert.asset_id).order_by(Alert.alert_id)
                        )],
                        "entities": list(db.scalars(select(CSE.cse_id).order_by(CSE.cse_id))),
                        "assets": list(db.scalars(select(Asset.asset_id).order_by(Asset.asset_id))),
                        "uploads": len(list(db.scalars(
                            select(AuditLog.id).where(AuditLog.action == "Dataset Uploaded")
                        ))),
                    }

            csv_header = "alert_id,cse_id,asset_id,timestamp,severity,category,source\n"
            original_rows = (
                "001,0007,0009,2026-06-01T00:00:00,High,Lateral Movement,Synthetic\n"
                "002,0007,0009,2026-06-01T00:05:00,High,Lateral Movement,Synthetic\n"
            )
            with patch.dict(app.dependency_overrides, {get_db: fixture_session}), patch.dict(
                os.environ, {
                    "SATSA_SUPERVISOR_TOKEN": "synthetic-upload-test",
                    "SATSA_ADMIN_TOKEN": "synthetic-admin-test",
                }
            ), TestClient(app) as client:

                def upload(rows):
                    return client.post(
                        "/api/upload",
                        files={"file": ("fixture.csv", csv_header + rows, "text/csv")},
                        headers={"Authorization": "Bearer synthetic-upload-test"},
                    )

                response = upload(original_rows)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "success")
                self.assertEqual(response.json()["rows_processed"], 2)
                snapshot = persisted()
                print(f"Upload HTTP {response.status_code}; rows_processed=2; stored={snapshot}")
                self.assertEqual(snapshot, {
                    "alerts": [("001", "0007", "0009"), ("002", "0007", "0009")],
                    "entities": ["0007"],
                    "assets": ["0009"],
                    "uploads": 1,
                })

                duplicate = upload(original_rows)
                self.assertEqual(duplicate.status_code, 409, duplicate.text)
                self.assertEqual(persisted(), snapshot)

                distinct = upload(
                    "1,0007,0009,2026-06-01T00:10:00,High,Lateral Movement,Synthetic\n"
                )
                self.assertEqual(distinct.status_code, 200, distinct.text)
                self.assertEqual(distinct.json()["rows_processed"], 1)
                self.assertEqual(persisted()["alerts"], snapshot["alerts"] + [("1", "0007", "0009")])
                self.assertEqual(persisted()["uploads"], 2)
                print("Exact replay: HTTP 409, storage unchanged; distinct ID '1': HTTP 200, 3 stored rows")
