import json
from datetime import timedelta
from pathlib import Path

import pytest
from test_period_reports import _seed_client_preview_data

from app.core.database import SessionLocal
from app.schemas.contracts import OfflineReportRequest
from app.services.offline_report import POINT_LIMIT, _envelope, render_offline_report
from app.services.period_reporting import PeriodReportDataService

URL = "/api/v1/reports/period/html"


def embedded(html):
    return json.loads(html.split('id="data">')[1].split("</script>")[0])


def test_html_selection_and_atomic_file(client, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setenv("THERMOPOWER_REPORT_OUTPUT_DIRECTORY", str(tmp_path))
    start, end, sid, count = _seed_client_preview_data()
    body = dict(
        start=(start + timedelta(seconds=30)).isoformat(),
        end=end.isoformat(),
        session_ids=[sid],
        channels=[25],
        include_power=False,
        include_temperatures=True,
        output_name="Resultado.html",
        title="</title><script>bad()</script>",
        notes="PRIVATE",
    )
    assert client.post(URL, json=body).status_code == 401
    response = client.post(URL, json=body, headers=auth_headers)
    assert response.status_code == 200, response.text[:300]
    assert response.headers["content-type"].startswith("text/html")
    assert "Resultado.html" in response.headers["content-disposition"]
    html = response.text
    assert "Carcaça" not in html and "PRIVATE" not in html and "Potência média" not in html
    assert "<script>bad" not in html and "default-src 'none'" in html
    [thermal] = embedded(html)["series"]
    assert thermal["label"].startswith("T25")
    assert len(thermal["points"]) == count - 1
    assert thermal["points"][0][1] == 60.1
    saved = client.post(URL, json={**body, "destination": "local"}, headers=auth_headers)
    path = Path(saved.json()["path"])
    assert path.is_relative_to(tmp_path) and path.name == "Resultado.html"
    assert path.read_bytes() == response.content
    electric = client.post(
        URL,
        json={**body, "channels": [], "include_power": True, "include_temperatures": False},
        headers=auth_headers,
    )
    [power] = embedded(electric.text)["series"]
    assert power["unit"] == "W" and "T25" not in electric.text
    assert "780,00 W" in electric.text and "voltage_v" not in electric.text


@pytest.mark.parametrize(
    "changes",
    [
        {"session_ids": None},
        {"session_ids": [1, 2]},
        {"channels": None},
        {"channels": []},
        {"include_temperatures": False},
        {"include_electrical_details": True},
    ],
)
def test_html_rejects_ambiguous_scope(client, auth_headers, changes):
    payload = dict(
        start="2026-01-01T00:00Z",
        end="2026-01-02T00:00Z",
        session_ids=[1],
        channels=[1],
        include_temperatures=True,
        include_power=True,
    )
    assert client.post(URL, headers=auth_headers, json={**payload, **changes}).status_code == 422


def test_html_allowlist_and_script_injection(client):
    start, end, sid, _ = _seed_client_preview_data()
    req = OfflineReportRequest(
        start=start,
        end=end,
        session_ids=[sid],
        channels=[25, 26],
        include_power=True,
        include_temperatures=True,
    )
    with SessionLocal() as db:
        data = PeriodReportDataService(db).collect(req)
    data["company_identity"] = dict(
        company_name="Org <test>",
        laboratory="Lab",
        identity_id="INTERNAL",
        logo="https://example.invalid/logo",
    )
    data["statistics"]["channels"][0]["label"] = "</script><script>BAD()</script>"
    html = render_offline_report(data, req).decode()
    assert "Org" not in html
    req.include_company_identity = True
    html = render_offline_report(data, req).decode()
    assert "Org &lt;test&gt;" in html and "INTERNAL" not in html and "example.invalid" not in html
    assert "<script>BAD" not in html and len(embedded(html)["series"]) == 3


def test_html_large_series_preserves_real_points_and_extrema():
    points = [(n, 20 + n % 10) for n in range(86401)]
    points[513] = (513, 0)
    points[55555] = (55555, 999)
    sample = _envelope(points)
    assert len(sample) <= POINT_LIMIT and sample == sorted(sample)
    assert all(points[t] == (t, value) for t, value in sample)
    assert {points[0], points[-1], points[513], points[55555]} <= set(sample)
