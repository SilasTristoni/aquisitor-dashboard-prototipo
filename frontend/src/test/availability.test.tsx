import { fireEvent, render, screen } from "@testing-library/react";
import { Line, LineChart, XAxis, YAxis } from "recharts";
import { ReadingGapMarkers } from "../components/ReadingGapMarkers";
import { availabilityAxis, availabilityDomain, type AvailabilityInterval } from "../utils/availability";
import { chartSeriesRows } from "../utils/chartPresentation";

const at = (second: number) => new Date(Date.UTC(2026, 9, 27, 12) + second * 1000).toISOString();
const intervals: AvailabilityInterval[] = [10, 40].map(start => ({ start: at(start), end: at(start + 10), confirmed_until: at(start + 10), end_reason: "reading_resumed", source: "electrical", evidence: "backend_observed_v1" }));

test("two confirmed outages connect the real points and disclose the loss only on interaction", () => {
  const rows = [0, 5, 9, 20, 39, 50, 60].map(time => ({ axisValue: time, power: time === 5 ? 0 : 100 + time, t1: 25 + time }));
  const snapshot = structuredClone(rows);
  const gaps = intervals.map(item => ({ source: item.source, after: item.start, before: item.confirmed_until }));
  const { container } = render(<LineChart width={800} height={350} data={rows}>
    <XAxis dataKey="axisValue" type="number" domain={availabilityDomain(rows)} /><YAxis yAxisId="power" />
    <Line dataKey="power" yAxisId="power" isAnimationActive={false} />
    <ReadingGapMarkers gaps={gaps} intervals={intervals} axisTime={availabilityAxis("synchronized", at(0))} />
  </LineChart>);
  const path = container.querySelector("path.recharts-line-curve")!.getAttribute("d")!;
  expect(path.match(/M/g)).toHaveLength(1);
  expect(path.match(/L/g)).toHaveLength(6);
  expect(screen.queryByRole("tooltip")).toBeNull();
  const hits = container.querySelectorAll(".gap-hit");
  expect(hits).toHaveLength(2);
  for (const hit of hits) {
    fireEvent.pointerMove(hit, { clientX: 100, clientY: 100 });
    expect(screen.getByRole("tooltip")).toHaveTextContent("desconexão confirmada");
    fireEvent.pointerLeave(hit);
    expect(screen.queryByRole("tooltip")).toBeNull();
  }
  expect(rows).toEqual(snapshot);
  expect(rows.filter(row => row.power === 0)).toHaveLength(1);
});

test("unknown intervals and open sensors cannot create points before, between or after readings", () => {
  const rows = [{ axisValue: 9, power: 10, t1: null }, { axisValue: 20, power: 0, t1: 45 }];
  expect(availabilityDomain(rows)).toEqual([9,20]);
  expect(chartSeriesRows(rows, "power")).toEqual(rows);
  expect(chartSeriesRows(rows, "t1")).toEqual([rows[1]]);
  expect(chartSeriesRows([], "t1")).toEqual([]);
});
