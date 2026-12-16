import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Activity, Download, LogOut } from "lucide-react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, download } from "../api";
import { useAuth } from "../auth";
import LoginPage from "./LoginPage";

type Lab = { id: number; name: string };
type Agent = {
  id: string;
  name: string;
  protocol: string;
  online: boolean;
  revoked: boolean;
  last_sync: string | null;
  current_run: number | null;
  desired: string;
  status: {
    pending?: number;
    state?: string;
    version?: string;
    port?: string;
    free_bytes?: number;
  };
};
type Run = Lab & {
  last_seq: number;
  equipment: string;
  operator: string;
  started_at: string;
  ended_at: string | null;
  protocol: string;
};
type Audit = { id: number; action: string; actor: string; happened_at: string };
type Point = { time: string; watts: number | null; celsius: number | null };
type Key = { id: string; token: string };
const states: Record<string, string> = {
  idle: "Em espera",
  running: "Coletando",
  interrupted: "Aguardando retomada",
  draining: "Sincronizando",
  storage: "Verificar disco",
  usb: "Fonte indisponível",
};
const when = (time: string | null) =>
  time ? new Date(time).toLocaleString("pt-BR") : "—";
const message = (e: unknown) =>
  e instanceof Error ? e.message : "Falha de comunicação";
const actionLabel: Record<string, string> = {
  start: "Iniciar",
  stop: "Encerrar",
  resume: "Retomar",
  finish: "Finalizado",
  "create lab": "Cadastro de laboratório",
};

function auditText(action: string) {
  const [name, detail, flag] = action.split(" ");
  const labels: Record<string, string> = {
    register: "Agente registrado",
    rotate: "Credencial renovada",
    revoke: "Credencial revogada",
    access: flag === "true" ? "Acesso concedido" : "Acesso removido",
    archive: "Arquivo importado",
    export: "Relatório exportado",
  };
  if (states[name])
    return (
      states[name] + " · Interrupções de rede " + (detail?.split("=")[1] ?? "0")
    );
  if (name === "archive" && detail !== "import")
    return "Exportação do ensaio arquivado " + detail;
  return (
    (labels[name] ?? name) + " " + (name === "archive" ? "" : (detail ?? ""))
  );
}

function useList<T>(path: string, refresh: number, interval = 5000) {
  const [value, set] = useState<{ path: string; rows: T[]; error?: string }>({
    path: "",
    rows: [],
  });
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: number;
    async function load() {
      try {
        const rows = await api<T[]>("/fleet" + path, {
          signal: controller.signal,
        });
        if (!controller.signal.aborted) set({ path, rows });
      } catch (e) {
        if (!controller.signal.aborted)
          set({ path, rows: [], error: message(e) });
      } finally {
        if (!controller.signal.aborted)
          timer = window.setTimeout(load, interval);
      }
    }
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [path, refresh, interval]);
  return value.path === path ? value : { rows: [], error: "" };
}

function Pages({
  offset,
  count,
  move,
}: {
  offset: number;
  count: number;
  move: (n: number) => void;
}) {
  return offset || count === 50 ? (
    <div className="fleet-row">
      <button disabled={!offset} onClick={() => move(offset - 50)}>
        Anterior
      </button>
      <span>Página {offset / 50 + 1}</span>
      <button disabled={count < 50} onClick={() => move(offset + 50)}>
        Próxima
      </button>
    </div>
  ) : null;
}

export default function Fleet() {
  const { user, logout, loading } = useAuth();
  if (loading) return <p>Carregando…</p>;
  if (!user) return <LoginPage />;
  return <Console user={user} logout={logout} />;
}

function Console({
  user,
  logout,
}: {
  user: Lab & { role: string };
  logout: () => void;
}) {
  const [revision, bump] = useState(0);
  const [error, fail] = useState("");
  const [selection, choose] = useState(0);
  const [offset, page] = useState(0);
  const [key, reveal] = useState<Key>();
  const [busy, working] = useState(false);
  const labs = useList<Lab>("/labs?offset=" + offset, revision, 15000);
  const lab = labs.rows.find((l) => l.id === selection) ?? labs.rows[0];
  const admin = user.role === "admin";
  const send = useCallback(
    async (path: string, body?: unknown, method = "POST") => {
      working(true);
      fail("");
      reveal(undefined);
      try {
        const result = await api<Key>(
          path === "/users" ? path : "/fleet" + path,
          {
            method,
            body: body ? JSON.stringify(body) : undefined,
          },
        );
        if (result.token) reveal(result);
        bump((n) => n + 1);
      } catch (e) {
        fail(message(e));
      } finally {
        working(false);
      }
    },
    [],
  );
  return (
    <main className="fleet">
      <header>
        <Activity />
        <strong>ThermoPower Monitor</strong>
        <span>{user.name}</span>
        <button onClick={logout}>
          <LogOut size={16} /> Sair
        </button>
      </header>
      <div className="fleet-body">
        <div className="fleet-row">
          <h1>Laboratórios</h1>
          <select
            aria-label="Laboratório"
            value={lab?.id ?? ""}
            onChange={(e) => {
              choose(+e.target.value);
              reveal(undefined);
            }}
          >
            {labs.rows.map((l) => (
              <option key={l.id} value={l.id}>
                {l.name}
              </option>
            ))}
          </select>
          <Pages offset={offset} count={labs.rows.length} move={page} />
          {admin && (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void send("/labs", {
                  name: new FormData(e.currentTarget).get("name"),
                });
                e.currentTarget.reset();
              }}
            >
              <input
                name="name"
                aria-label="Novo laboratório"
                placeholder="Novo laboratório"
                required
                maxLength={100}
              />
              <button disabled={busy}>Cadastrar</button>
            </form>
          )}
        </div>
        {(error || labs.error) && <p role="alert">{error || labs.error}</p>}
        {key && (
          <section>
            <strong>
              Copie a credencial agora para a configuração local do agente.
            </strong>
            <p>
              Identificador <code>{key.id}</code>
            </p>
            <p>
              Token <code>{key.token}</code>
            </p>
            <button onClick={() => reveal(undefined)}>
              Ocultar credencial
            </button>
          </section>
        )}
        {lab ? (
          <LabPanel
            key={lab.id}
            {...{ lab, revision, send, admin, busy, fail }}
            operate={user.role !== "viewer"}
          />
        ) : (
          <p>Nenhum laboratório disponível.</p>
        )}
      </div>
    </main>
  );
}

function LabPanel({
  lab,
  revision,
  send,
  admin,
  busy,
  operate,
  fail,
}: {
  lab: Lab;
  revision: number;
  send: (path: string, body?: unknown, method?: string) => Promise<void>;
  admin: boolean;
  busy: boolean;
  operate: boolean;
  fail: (s: string) => void;
}) {
  const root = "/labs/" + lab.id;
  const [a, ap] = useState(0),
    [b, bp] = useState(0),
    [c, cp] = useState(0),
    [d, dp] = useState(0);
  const agents = useList<Agent>(root + "/agents?offset=" + a, revision);
  const runs = useList<Run>(root + "/runs?offset=" + b, revision);
  const [archiveOffset, archivePage] = useState(0);
  const archive = useList<Run>(
    root + "/archive?offset=" + archiveOffset,
    revision,
    30000,
  );
  const audit = useList<Audit>(root + "/audit?offset=" + c, revision, 15000);
  const members = useList<Lab>(
    admin ? "/users?offset=" + d : "",
    revision,
    30000,
  );
  const [selected, select] = useState(0);
  const active = runs.rows.find((r) => r.id === selected) ?? runs.rows[0];
  const [channel, change] = useState(1);
  const chart = useList<Point>(
    active ? "/runs/" + active.id + "/chart?channel=" + channel : "",
    revision,
    3000,
  );
  function register(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    void send("/agents", {
      lab: lab.id,
      equipment: data.get("equipment"),
      protocol: data.get("protocol"),
      interval_ms: Number(data.get("interval")) * 1000,
    });
  }
  const problem =
    archive.error ||
    agents.error ||
    runs.error ||
    audit.error ||
    members.error ||
    chart.error;
  return (
    <>
      {problem && <p role="alert">{problem}</p>}
      {admin && (
        <details>
          <summary>Cadastro de agentes e permissões</summary>
          <h3>Novo usuário</h3>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const form = e.currentTarget;
              void send("/users", Object.fromEntries(new FormData(form)));
              form.reset();
            }}
          >
            <input
              name="name"
              placeholder="Nome completo"
              minLength={2}
              required
            />
            <input name="email" type="email" placeholder="E-mail" required />
            <input
              name="password"
              type="password"
              placeholder="Senha inicial"
              autoComplete="new-password"
              required
              minLength={10}
              maxLength={72}
            />
            <select name="role" aria-label="Perfil">
              <option value="viewer">Visualizador</option>
              <option value="operator">Operador</option>
            </select>
            <button disabled={busy}>Criar usuário</button>
          </form>
          <h3>Novo agente</h3>
          <form onSubmit={register}>
            <input
              name="equipment"
              placeholder="Identificação única do equipamento"
              required
              maxLength={100}
            />
            <select name="protocol" aria-label="Modelo">
              <option value="simulator">Simulador</option>
              <option value="gpm8213_serial">GPM-8213</option>
              <option value="wh_xl32_modbus">WH-XL-32</option>
              <option value="at4532_serial">AT4532</option>
            </select>
            <label>
              Intervalo (s){" "}
              <input
                type="number"
                name="interval"
                min={1}
                max={60}
                required
                defaultValue={5}
              />
            </label>
            <button disabled={busy}>Registrar agente</button>
          </form>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const data = new FormData(e.currentTarget);
              void send(
                root +
                  "/members/" +
                  data.get("member") +
                  "?enabled=" +
                  data.get("access"),
                undefined,
                "PUT",
              );
            }}
          >
            <select name="member" aria-label="Usuário" required>
              {members.rows.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
            <select name="access" aria-label="Acesso">
              <option value="true">Permitir acesso</option>
              <option value="false">Remover acesso</option>
            </select>
            <button disabled={busy}>Aplicar permissão</button>
          </form>
          <Pages offset={d} count={members.rows.length} move={dp} />
        </details>
      )}
      <h2>Agentes</h2>
      <div className="fleet-grid">
        {agents.rows.map((agent) => {
          const path = "/agents/" + agent.id;
          const status = agent.status;
          return (
            <section key={agent.id}>
              <div className="fleet-row">
                <strong>{agent.name}</strong>
                <span className={agent.online ? "fleet-on" : ""}>
                  {agent.revoked
                    ? "Revogado"
                    : agent.online
                      ? "Conectado"
                      : "Sem comunicação"}
                </span>
              </div>
              <p>
                {agent.protocol === "simulator" ? "Simulação" : agent.protocol}{" "}
                · {status.port} {status.version}
              </p>
              <h3>
                {agent.desired === "stop"
                  ? "Encerramento solicitado"
                  : !agent.online
                    ? "Estado atual indisponível"
                    : (states[status.state ?? ""] ?? "Aguardando agente")}
              </h3>
              <p>
                Pendentes {status.pending ?? "—"} · Última sincronização{" "}
                {when(agent.last_sync)}
                {status.free_bytes !== undefined && (
                  <>
                    {" "}
                    · Disco livre {(status.free_bytes / 1073741824).toFixed(
                      1,
                    )}{" "}
                    GB
                  </>
                )}
              </p>
              {operate && (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    const name = new FormData(e.currentTarget).get("name");
                    void send(
                      path +
                        "/control/" +
                        (agent.current_run ? "stop" : "start"),
                      { name: name || "Encerrar" },
                    );
                  }}
                >
                  {!agent.current_run && (
                    <input
                      name="name"
                      placeholder="Nome do ensaio"
                      required
                      maxLength={100}
                    />
                  )}
                  <button
                    className="primary"
                    disabled={
                      busy ||
                      (!agent.current_run && !agent.online) ||
                      agent.desired === "stop"
                    }
                  >
                    {agent.current_run ? "Encerrar" : "Iniciar"}
                  </button>
                  {agent.current_run &&
                    ["interrupted", "storage"].includes(status.state ?? "") && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void send(path + "/control/resume", {
                            name: "Retomar",
                          })
                        }
                      >
                        Retomar
                      </button>
                    )}
                </form>
              )}
              {admin && (
                <details>
                  <summary>Credencial</summary>
                  <code>{agent.id}</code>
                  <div className="fleet-row">
                    {["rotate", "revoke"].map((action) => (
                      <button
                        key={action}
                        disabled={busy}
                        onClick={() => {
                          if (
                            confirm(
                              "Invalidar a credencial atual? Isso interrompe a sincronização até reconfigurar o agente.",
                            )
                          )
                            void send(path + "/credentials/" + action);
                        }}
                      >
                        {action === "rotate" ? "Renovar" : "Revogar"}
                      </button>
                    ))}
                  </div>
                </details>
              )}
            </section>
          );
        })}
      </div>
      <Pages offset={a} count={agents.rows.length} move={ap} />
      {active && (
        <section>
          <div className="fleet-row">
            <h2>{active.name}</h2>
            <select
              aria-label="Canal térmico"
              value={channel}
              onChange={(e) => change(+e.target.value)}
            >
              {Array.from({ length: 32 }, (_, i) => (
                <option key={i} value={i + 1}>
                  T{i + 1}
                </option>
              ))}
            </select>
            {["pdf", "xlsx"].map((t) => (
              <button
                key={t}
                onClick={() =>
                  download(
                    "/fleet/runs/" + active.id + "/" + t,
                    "ensaio-" + active.id + "." + t,
                  ).catch((e) => fail(message(e)))
                }
              >
                <Download size={15} />
                {t.toUpperCase()}
              </button>
            ))}
          </div>
          <p>
            {active.protocol === "simulator" ? "Simulação · " : ""}
            {active.equipment} · {active.operator} · {active.last_seq} leituras
            sincronizadas · Últimas 600 leituras
          </p>
          <ResponsiveContainer width="100%" height={290}>
            <LineChart
              data={chart.rows.map((p) => ({
                ...p,
                clock: Date.parse(p.time),
              }))}
            >
              <CartesianGrid vertical={false} stroke="#e2e8f0" />
              <XAxis
                dataKey="clock"
                type="number"
                domain={["dataMin", "dataMax"]}
                tickFormatter={(v) => new Date(v).toLocaleTimeString("pt-BR")}
                minTickGap={40}
              />
              <YAxis width={55} unit=" W" yAxisId="w" />
              <YAxis width={60} orientation="right" unit=" °C" yAxisId="t" />
              <Tooltip
                labelFormatter={(v) =>
                  new Date(Number(v)).toLocaleString("pt-BR")
                }
              />
              <Line
                name="Potência (W)"
                yAxisId="w"
                dataKey="watts"
                stroke="#3569ed"
                isAnimationActive={false}
                dot={chart.rows.length < 30}
              />
              <Line
                name={"T" + channel + " (°C)"}
                yAxisId="t"
                dataKey="celsius"
                stroke="#d56017"
                isAnimationActive={false}
                dot={chart.rows.length < 30}
              />
            </LineChart>
          </ResponsiveContainer>
        </section>
      )}
      <section>
        <h2>Histórico</h2>
        {runs.rows.map((r) => (
          <button className="fleet-run" key={r.id} onClick={() => select(r.id)}>
            <strong>{r.name}</strong>
            <span>
              {when(r.started_at)} ·{" "}
              {r.ended_at ? "Finalizado" : "Em andamento"} · {r.last_seq}{" "}
              leituras
            </span>
          </button>
        ))}
        <Pages
          offset={b}
          count={runs.rows.length}
          move={(n) => {
            bp(n);
            select(0);
          }}
        />
      </section>
      {(archive.rows.length > 0 || archiveOffset > 0) && (
        <details>
          <summary>Ensaios importados do desktop</summary>
          {archive.rows.map((r) => (
            <div className="fleet-row" key={r.id}>
              <strong>
                {r.name} · {when(r.started_at)}
              </strong>
              {["pdf", "xlsx"].map((t) => (
                <button
                  key={t}
                  onClick={() =>
                    download(
                      "/fleet" + root + "/archive/" + r.id + "/" + t,
                      "arquivo-" + r.id + "." + t,
                    ).catch((e) => fail(message(e)))
                  }
                >
                  {t.toUpperCase()}
                </button>
              ))}
            </div>
          ))}
          <Pages
            offset={archiveOffset}
            count={archive.rows.length}
            move={archivePage}
          />
        </details>
      )}
      <details>
        <summary>Auditoria do laboratório</summary>
        {audit.rows.map((e) => (
          <p key={e.id}>
            {when(e.happened_at)} ·{" "}
            {actionLabel[e.action] ?? auditText(e.action)} · {e.actor}
          </p>
        ))}
        <Pages offset={c} count={audit.rows.length} move={cp} />
      </details>
    </>
  );
}
