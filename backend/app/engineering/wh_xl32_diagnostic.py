"""Bounded, read-only WH-XL-32 characterization using the production decoder."""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from app.adapters.wh_xl32 import WhXl32Adapter


async def collect(args, output):
    adapter = WhXl32Adapter(args.port, args.baud, args.unit, grouped=args.grouped)
    deadline = monotonic() + args.duration
    try:
        await adapter.connect()
        while True:
            started = monotonic()
            try:
                reading = await adapter.sweep()
                record = {
                    "at": reading.timestamp.isoformat(),
                    "temperature_c": reading.temperatures_c,
                    "quality": reading.channel_quality,
                    "strategy": reading.raw_payload["strategy"],
                    "queries": adapter.last_queries,
                    "seconds": monotonic() - started,
                }
            except (OSError, ValueError, RuntimeError) as exc:
                record = {"error": str(exc), "at": datetime.now(UTC).isoformat()}
                if not adapter.grouped:
                    raise
                record["fallback"] = "individual"
                output.write(json.dumps(record) + "\n")
                output.flush()
                adapter.grouped = False
                await adapter.disconnect()
                await asyncio.sleep(2)
                await adapter.connect()
                continue
            output.write(json.dumps(record) + "\n")
            output.flush()
            if monotonic() + 1 >= deadline:
                break
            await asyncio.sleep(1)
    finally:
        await adapter.disconnect()


def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", required=True)
    parser.add_argument("--unit", type=int, default=1, choices=range(1, 248))
    parser.add_argument("--baud", type=int, default=19200)
    parser.add_argument("--duration", type=int, default=0, choices=range(0, 3601))
    parser.add_argument("--grouped", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    with args.output.open("x", encoding="utf-8") as output:
        try:
            asyncio.run(collect(args, output))
        except Exception as exc:
            output.write(json.dumps({"error": str(exc)}) + "\n")
            raise SystemExit(1) from exc
