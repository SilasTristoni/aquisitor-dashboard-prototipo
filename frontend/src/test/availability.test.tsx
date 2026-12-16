import { chartSeriesRows } from "../utils/chartPresentation";
import { availabilityDomain } from "../utils/availability";

test.each([1, 5, 15, 30, 60])("retains real measurements across a %i second interval", gap => {
  const rows = [
    { axisValue: 0, power: 0, t1: 25 },
    { axisValue: 1, power: 180, t1: null },
    { axisValue: 1 + gap, power: null, t1: 210 },
    { axisValue: 2 + gap, power: 35, t1: 190 },
  ];
  const snapshot = structuredClone(rows);
  expect(chartSeriesRows(rows, "power")).toEqual([rows[0], rows[1], rows[3]]);
  expect(chartSeriesRows(rows, "t1")).toEqual([rows[0], rows[2], rows[3]]);
  expect(rows).toEqual(snapshot);
});

test("unknown intervals and open sensors cannot create points before, between or after readings", () => {
  const rows = [{ axisValue: 9, power: 10, t1: null }, { axisValue: 20, power: 0, t1: 45 }];
  expect(availabilityDomain(rows)).toEqual([9,20]);
  expect(chartSeriesRows(rows, "power")).toEqual(rows);
  expect(chartSeriesRows(rows, "t1")).toEqual([rows[1]]);
  expect(chartSeriesRows([], "t1")).toEqual([]);
});
