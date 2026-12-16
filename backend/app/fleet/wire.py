"""Common values on both sides of the HTTPS connection. No server imports."""

import hashlib
import json
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.adapters.base import DeviceReading

Protocol = Literal["simulator", "gpm8213_serial", "wh_xl32_modbus", "at4532_serial"]
VERSION = "0.7.1-fleet.1"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Profile(Contract):
    protocol: Protocol
    equipment: str = Field(min_length=1, max_length=100)
    interval_ms: int = Field(default=1000, ge=1000, le=60000)


class Heartbeat(Profile):
    version: str = Field(max_length=40)
    run: int | None = None
    generation: int = 0
    state: Literal["idle", "running", "interrupted", "draining", "storage", "usb"]
    pending: int = Field(ge=0)
    free_bytes: int = Field(ge=0)
    last_seq: int = Field(ge=0)
    outages: int = Field(ge=0)
    port: str | None = Field(None, max_length=40)


class Command(Contract):
    action: Literal["idle", "start", "stop"]
    run: int | None
    generation: int


class Sample(DeviceReading):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    received_timestamp: AwareDatetime
    timestamp: AwareDatetime
    device_timestamp: AwareDatetime | None
    seq: int = Field(ge=1, le=2147483647)


class Batch(Contract):
    run: int
    samples: list[Sample] = Field(min_length=1, max_length=100)


def digest(value):
    data = json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()
