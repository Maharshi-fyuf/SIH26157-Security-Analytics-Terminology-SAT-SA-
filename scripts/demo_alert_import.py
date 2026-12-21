"""Verify synthetic alert import through a disposable local SAT-SA server."""

import json
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


ALERTS = """alert_id,cse_id,asset_id,timestamp,severity,category,source
DEMO-A1,DEMO-NORTH,DEMO-N1,2026-01-01T10:00:00Z,Low,Policy Violation,Synthetic
DEMO-A2,DEMO-SOUTH,DEMO-S1,2026-01-01T10:05:00Z,High,Lateral Movement,Synthetic
"""


def read_json(url, **kwargs):
    with urlopen(Request(url, **kwargs), timeout=30) as response:
        return json.load(response)


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def verify(base_url, token):
    boundary = "satsa-" + secrets.token_hex(16)
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="demo-alerts.csv"\r\n'
        "Content-Type: text/csv\r\n\r\n"
        f"{ALERTS}\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    upload = read_json(
        base_url + "/api/upload",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
    )
    require(upload["status"] == "success" and upload["rows_processed"] == 2,
            f"Expected two imported alerts; got {upload!r}.")

    stats = read_json(base_url + "/api/dashboard")["stats"]
    require(stats["alerts_analyzed"] == 2 and stats["cases_analyzed"] == 0,
            f"Expected two persisted alerts and no imported cases; got {stats!r}.")

    findings = read_json(base_url + "/api/findings?cse_id=DEMO-NORTH")
    require(any(
        finding["finding_id"] == "F-NEG-CAT-DEMO-NORTH"
        and any(row.get("missing_category") == "Lateral Movement"
                for row in finding["evidence"])
        for finding in findings
    ), f"Expected DEMO-NORTH's missing-category finding; got {findings!r}.")

    print("PASS: 2 alerts imported and persisted; no cases imported.")
    print("PASS: DEMO-NORTH shows a finding for the missing Lateral Movement category.")


def main():
    import uvicorn

    with tempfile.TemporaryDirectory(prefix="satsa-alert-demo-") as directory:
        database = Path(directory, "demo.db").as_posix()
        # Do not inherit the caller's database or production credentials.
        os.environ["DATABASE_URL"] = f"sqlite:///{database}"
        os.environ["SATSA_ADMIN_TOKEN"] = secrets.token_urlsafe(32)
        token = os.environ["SATSA_SUPERVISOR_TOKEN"] = secrets.token_urlsafe(32)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"

            server = uvicorn.Server(
                uvicorn.Config("backend.main:app", log_level="warning")
            )
            worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
            worker.start()
            try:
                deadline = time.monotonic() + 30
                while not server.started and worker.is_alive() and time.monotonic() < deadline:
                    time.sleep(0.05)
                require(server.started, "The local SAT-SA server did not start.")
                try:
                    verify(base_url, token)
                except URLError as error:
                    raise RuntimeError(f"Local SAT-SA request failed: {error}") from error
            finally:
                server.should_exit = True
                worker.join()

        from backend.database.database import engine

        engine.dispose()


if __name__ == "__main__":
    main()
