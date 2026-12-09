from .database import engine, Base, SessionLocal, get_db
from .models import CSE, Asset, Alert, Case, Escalation, Telemetry, Finding, RemediationAction, GroundTruth, AuditLog
from sqlalchemy import inspect, text

def init_db():
    Base.metadata.create_all(bind=engine)
    columns = {column["name"] for column in inspect(engine).get_columns("findings")}
    with engine.begin() as connection:
        if "rule_category" not in columns:
            connection.execute(text("ALTER TABLE findings ADD COLUMN rule_category VARCHAR(50)"))
        if "active" not in columns:
            connection.execute(text("ALTER TABLE findings ADD COLUMN active BOOLEAN DEFAULT TRUE NOT NULL"))
