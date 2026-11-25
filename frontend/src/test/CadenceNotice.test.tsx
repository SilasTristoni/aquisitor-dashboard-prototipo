import { render, screen } from "@testing-library/react";
import { AcquisitionDiagnostics } from "../components/AcquisitionDiagnostics";
import { CadenceNotice } from "../components/CadenceNotice";

test("cadência reduzida válida fica nos detalhes e falhas permanecem destacadas", () => {
  const status = { device_id: 1, state: "connected", connected: true, cadence_degraded: false };
  const view = render(<CadenceNotice status={status} />);
  expect(view.container).toBeEmptyDOMElement();
  view.rerender(<CadenceNotice status={{ ...status, cadence_degraded: true }} />);
  expect(screen.getByText("Cadência térmica reduzida · As medições continuam válidas.")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  for (const failure of [{ persistent_failure: true }, { state: "recovering" }, { last_error: "Porta perdida" }, { last_error: "Dado inválido" }, { state: "interrupted" }]) {
    view.rerender(<CadenceNotice status={{ ...status, cadence_degraded: true, ...failure }} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Falha na aquisição térmica");
    expect(screen.queryByText("Cadência térmica reduzida · As medições continuam válidas.")).not.toBeInTheDocument();
  }
});

test("diagnóstico WH mostra varreduras Modbus e custo de persistência", () => {
  render(<AcquisitionDiagnostics devices={[{
    device_id: 1, connected: true, protocol: "wh_xl32_modbus",
    acquisition_diagnostics: {scans_complete: 14, open_channels: 24},
    pipeline: {last_commit_ms: 200, ws_drops: 0},
  }]} />);
  expect(screen.getByText("Varreduras completas").parentElement).toHaveTextContent("14");
  expect(screen.getByText("Canais OPEN").parentElement).toHaveTextContent("24");
  expect(screen.getByText("Última gravação do lote (ms)").parentElement).toHaveTextContent("200");
  expect(screen.queryByText("Total FETCH")).not.toBeInTheDocument();
});
