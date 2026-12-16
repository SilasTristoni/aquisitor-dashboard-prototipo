import { act, render, screen, fireEvent } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import Fleet from "../pages/Fleet";
import { api } from "../api";

const auth = vi.hoisted(() => ({
  user: { id: 1, name: "Piloto", role: "viewer" },
  loading: false,
  logout: vi.fn(),
}));
vi.mock("../auth", () => ({ useAuth: () => auth }));
vi.mock("../api", () => ({ api: vi.fn(), download: vi.fn() }));
vi.mock("../pages/LoginPage", () => ({ default: () => null }));

function setup(role: string) {
  auth.user.role = role;
  vi.mocked(api).mockImplementation(async (path) => {
    if (path.startsWith("/fleet/labs?"))
      return [{ name: "Laboratório piloto", id: 5 }];
    if (path.startsWith("/fleet/labs/5/agents?"))
      return [
        {
          id: "a",
          name: "Agente 1",
          protocol: "simulator",
          online: true,
          status: { state: "idle", pending: 0 },
        },
      ];
    return [];
  });
  render(<Fleet />);
}

it("isola os controles de operação do perfil visualizador", async () => {
  setup("viewer");
  expect(await screen.findByText("Agente 1")).toBeInTheDocument();
  expect(screen.queryByText("Iniciar")).toBeNull();
  expect(screen.queryByText("Registrar agente")).toBeNull();
});

it("envia o comando do operador somente ao agente escolhido", async () => {
  setup("operator");
  fireEvent.change(await screen.findByPlaceholderText("Nome do ensaio"), {
    target: { value: "Ensaio A" },
  });
  await act(async () => {fireEvent.click(screen.getByText("Iniciar"));});
  expect(api).toHaveBeenCalledWith("/fleet/agents/a/control/start", {
    method: "POST",
    body: JSON.stringify({ name: "Ensaio A" }),
  });
  expect(screen.queryByText("Registrar agente")).toBeNull();
});
