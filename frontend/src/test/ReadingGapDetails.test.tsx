import { fireEvent, render, screen } from "@testing-library/react";
import { ReadingGapDetails } from "../components/ReadingGapMarkers";

test("monta os intervalos sob demanda e permite consultar a última página", () => {
  const gap = { source: "thermal" as const, after: "2026-12-09T12:00:00Z", before: "2026-12-09T12:00:05Z" };
  render(<ReadingGapDetails gaps={Array.from({ length: 201 }, () => gap)} />);
  const details = screen.getByText(/201 lacunas/).closest("details")!;
  expect(details.querySelectorAll("li")).toHaveLength(0);
  details.open = true;
  fireEvent(details, new Event("toggle"));
  expect(screen.getAllByRole("listitem")).toHaveLength(100);
  fireEvent.click(screen.getByRole("button", { name: "Próxima" }));
  fireEvent.click(screen.getByRole("button", { name: "Próxima" }));
  expect(screen.getAllByRole("listitem")).toHaveLength(1);
  expect(screen.getByRole("list")).toHaveAttribute("start", "201");
});
