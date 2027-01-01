"""LAY-09：多图队列交给有界 worker。"""

from __future__ import annotations

import time

from tests.conftest import make_png_bytes, upload_png


def test_batch_jobs_queue_and_finish(client):
    client.post("/api/models/demo/load")
    ids = [upload_png(client, make_png_bytes())["upload_id"] for _ in range(2)]
    response = client.post("/api/jobs/batch", json={"upload_ids": ids, "mode": "demo"})
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["queued"] == 2 and len(payload["jobs"]) == 2
    for _ in range(80):
        states = [client.get(f"/api/jobs/{job['job_id']}").json()["status"] for job in payload["jobs"]]
        if all(state in {"SUCCEEDED", "FAILED"} for state in states):
            break
        time.sleep(0.05)
    assert states == ["SUCCEEDED", "SUCCEEDED"]
