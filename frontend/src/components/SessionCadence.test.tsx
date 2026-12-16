import { fireEvent, render, screen } from "@testing-library/react";
import { cadencePayload, SessionCadence, useSessionCadence } from "./SessionCadence";

function Form() {
  const value = useSessionCadence();
  return <><SessionCadence value={value} electrical thermal />
    <output>{JSON.stringify(cadencePayload(value, true, true))}</output></>;
}

test("keeps device defaults and sends the selected independent or linked periods in milliseconds", () => {
  render(<Form />);
  const result = () => JSON.parse(screen.getByRole("status").textContent || "{}");
  expect(result()).toEqual({});
  fireEvent.change(screen.getByLabelText("Intervalo térmico"), { target: { value: "3000" } });
  fireEvent.change(screen.getByLabelText("Intervalo elétrico"), { target: { value: "1000" } });
  expect(result()).toEqual({ electrical_interval_ms: 1000, thermal_interval_ms: 3000 });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.change(screen.getByLabelText("Intervalo das duas fontes"), { target: { value: "2000" } });
  expect(result()).toEqual({ electrical_interval_ms: 2000, thermal_interval_ms: 2000 });
  fireEvent.click(screen.getByRole("checkbox"));
  expect(result()).toEqual({ electrical_interval_ms: 2000, thermal_interval_ms: 3000 });
});
