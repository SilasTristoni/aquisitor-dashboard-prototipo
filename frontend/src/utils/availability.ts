import { parseUtcTimestamp, type TimeAxisMode } from "./chartPresentation";

export type AvailabilityInterval = {
  start: string; confirmed_until: string; end: string | null;
  end_reason: string | null; source: "electrical"; evidence: "backend_observed_v1";
};

export function availabilityAxis(mode: TimeAxisMode, origin: string) {
  return (timestamp: string) => mode === "real" ? parseUtcTimestamp(timestamp)
    : (parseUtcTimestamp(timestamp) - parseUtcTimestamp(origin)) / 1000;
}

export function availabilityDomain(rows: Record<string, unknown>[]): [number, number] {
  const values = rows.map(row => Number(row.axisValue)).filter(Number.isFinite);
  const min = values.length ? Math.min(...values) : 0;
  return [min, values.length ? Math.max(min + 0.001, ...values) : 1];
}
