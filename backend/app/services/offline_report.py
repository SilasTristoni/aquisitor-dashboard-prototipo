"""Standalone HTML. Only explicitly selected series cross this boundary."""

import base64
import hashlib
import json
import math
from html import escape
from pathlib import Path
from string import Template
from zoneinfo import ZoneInfo

from app.schemas.contracts import OfflineReportRequest
from app.services.period_documents import CHANNEL_COLORS, POWER_COLOR

POINT_LIMIT = 2048


def _envelope(points):
    """Keep real endpoints and local extrema in chronological order, including true zero."""
    if len(points) <= POINT_LIMIT:
        return points
    width = math.ceil(len(points) / (POINT_LIMIT // 4))
    result = []
    for i in range(0, len(points), width):
        group = points[i : i + width]
        indices = range(len(group))
        values = [item[1] for item in group]
        keep = {
            0,
            len(group) - 1,
            min(indices, key=values.__getitem__),
            max(indices, key=values.__getitem__),
        }
        result.extend(group[j] for j in sorted(keep))
    return result


def _number(value, precision=2):
    return f"{value:,.{precision}f}".translate(str.maketrans(",.", ".,"))


def render_offline_report(data: dict, request: OfflineReportRequest) -> bytes:
    stats = data["statistics"]
    cards, rows, series = [], [], []
    zone = ZoneInfo(request.timezone)

    def card(name, value):
        cards.append(f"<article>{escape(name)}<strong>{escape(value)}</strong></article>")

    def add(label, unit, color, summary, readings):
        points = [
            (round(stamp.timestamp() * 1000, 3), value)
            for stamp, value in readings
            if value is not None and math.isfinite(value)
        ]
        if not points:
            return
        points.sort(key=lambda point: point[0])
        series.append(
            {
                "label": label,
                "unit": unit,
                "color": color,
                "points": _envelope(points),
            }
        )
        cells = "".join(f"<td>{_number(summary[k])}</td>" for k in ("min", "mean", "max"))
        rows.append(
            f'<tr><th scope="row">{escape(label)} ({unit})</th>'
            f"<td>{_number(summary['count'], 0)}</td>{cells}</tr>"
        )

    if request.include_power:
        power = stats["electrical"]["active_power_w"]
        if power["count"]:
            add(
                "Potência",
                "W",
                POWER_COLOR,
                power,
                ((p["timestamp"], p["active_power_w"]) for p in data["electrical"]),
            )
            card("Pico de potência", _number(power["max"]) + " W")
            card("Potência média", _number(power["mean"]) + " W")
            energy = stats["electrical"]["energy_wh"]
            if energy is not None:
                card("Energia estimada", _number(energy, 3) + " Wh")

    if request.include_temperatures:
        channels = [c for c in stats["channels"] if c["channel"] in request.channels and c["count"]]
        if channels:
            hottest = max(channels, key=lambda c: c["max"])
            card("Máxima · T" + str(hottest["channel"]), _number(hottest["max"]) + " °C")
        for item in channels:
            ch = item["channel"]
            add(
                item["label"],
                "°C",
                CHANNEL_COLORS[(ch - 1) % len(CHANNEL_COLORS)],
                item,
                [(p["timestamp"], p["channels"].get(ch)) for p in data["temperatures"]],
            )
    if not series:
        raise ValueError("Nenhuma leitura válida na seleção para o HTML.")

    company = ""
    if request.include_company_identity:
        identity = data["company_identity"]
        logo = identity.get("logo") or ""
        if logo.startswith("data:image/png;base64,"):
            company = f'<img alt="Logotipo" src="{escape(logo)}">'
        company += escape(
            " · ".join(filter(None, [identity["company_name"], identity["laboratory"]]))
        )

    # Never embed complete report objects, user notes, device records or the portal payload.
    payload = json.dumps(
        {
            "start": request.start.timestamp() * 1000,
            "end": request.end.timestamp() * 1000,
            "zone": request.timezone,
            "series": series,
        },
        allow_nan=False,
        separators=(",", ":"),
    ).replace("<", r"\u003c")
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    script = template.split("<script>", 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    period = " até ".join(
        t.astimezone(zone).strftime("%d/%m/%Y %H:%M:%S") for t in (request.start, request.end)
    )
    return (
        Template(template)
        .substitute(
            title=escape(request.title),
            company=company,
            period=escape(period + " · " + request.timezone),
            cards="".join(cards),
            rows="".join(rows),
            payload=payload,
            digest=digest,
        )
        .encode()
    )
