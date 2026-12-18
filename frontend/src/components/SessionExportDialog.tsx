import { useEffect, useId, useState } from "react";
import { api } from "../api";

const formats = {
  html: "HTML interativo · offline",
  pdf: "PDF técnico", "executive.pdf": "Resumo executivo · PDF",
  xlsx: "XLSX técnico", csv: "CSV", png: "Gráfico · PNG", jpeg: "Gráfico · JPEG",
  "executive.png": "Resumo executivo · PNG", "executive.jpeg": "Resumo executivo · JPEG",
};
export type SessionExportFormat = keyof typeof formats;
export type ExportChoice = {
  format: SessionExportFormat; destination: "local" | "browser";
  name: string; filename: string;
  offline?: { channels: number[]; power: boolean; identity: boolean };
};

export function SessionExportDialog({ sessionId, title, initial, canSave, busy, close, submit, scope }: {
  sessionId: number; title: string; initial: SessionExportFormat; canSave: boolean;
  scope?: { period: string; channels: number[]; labels: Record<string, string>; selected: number[]; power: boolean };
  busy: boolean; close: () => void; submit: (choice: ExportChoice) => void;
}) {
  const heading = useId();
  const [format, setFormat] = useState(initial);
  const [selected, setSelected] = useState(scope?.selected ?? []);
  const [power, setPower] = useState(scope?.power ?? false);
  const [identity, setIdentity] = useState(false);
  const [name, setName] = useState(title);
  const [destination, setDestination] = useState<"local" | "browser">(canSave ? "local" : "browser");
  const [preview, setPreview] = useState<{key: string; filename: string; folder: string | null}>();
  const [error, setError] = useState("");
  const extension = format.split(".").at(-1)!;
  const key = new URLSearchParams({ name, extension, session_id: String(sessionId) }).toString();
  useEffect(() => {
    let current = true;
    const timer = window.setTimeout(() => {
      setError("");
      api<{filename: string; folder: string | null}>(`/reports/period/export-name?${key}`)
        .then(value => { if (current) setPreview({key, ...value}); })
        .catch(reason => { if (current) setError(reason.message); });
    }, 100);
    return () => { current = false; window.clearTimeout(timer); };
  }, [key]);
  const offline = format === "html" ? { channels: selected, power, identity } : undefined;
  const ready = preview?.key === key && Boolean(preview?.filename) &&
    (!offline || (scope && (power || selected.length > 0)));
  return <div className="modal-backdrop"><form role="dialog" aria-modal="true" aria-labelledby={heading} className="modal"
    onSubmit={event => {event.preventDefault(); if (ready && preview && !busy) submit({format, destination, name, filename: preview.filename, offline});}}
    onKeyDown={event => { if (event.key === "Escape" && !busy) close(); }}>
    <div className="modal-head"><h2 id={heading}>Exportar ensaio</h2></div>
    <p>{title}</p>
    <label className="field"><span>Nome do arquivo</span><input autoFocus maxLength={240} value={name} onChange={event => setName(event.target.value)} /></label>
    <label className="field"><span>Formato</span><select value={format} onChange={event => setFormat(event.target.value as SessionExportFormat)}>{Object.entries(formats).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select></label>
    {offline && (scope ? <fieldset className="control-group">
      <legend>Conteúdo do HTML</legend>
      <p className="hint">{scope.period} · O nome do arquivo será o título do relatório.</p>
      <div className="choice-row" style={{maxHeight: "24vh", overflowY: "auto"}}>
        {scope.channels.map(channel => <label className="choice-control" key={channel}>
          <input type="checkbox" checked={selected.includes(channel)} onChange={event =>
            setSelected(event.target.checked ? [...selected, channel] : selected.filter(c => c !== channel))} />
          {scope.labels[channel] ?? `T${channel}`}
        </label>)}
      </div>
      <label className="choice-control"><input type="checkbox" checked={power} onChange={e => setPower(e.target.checked)} />Potência e energia</label>
      <label className="choice-control"><input type="checkbox" checked={identity} onChange={e => setIdentity(e.target.checked)} />Empresa, unidade e logotipo</label>
      {!power && !selected.length && <p role="alert">Escolha ao menos uma série.</p>}
      <p className="hint">Arquivo independente, sem internet, senha, expiração ou revogação. Quem receber a cópia poderá ver e repassar as séries incluídas e seus indicadores. Notas e dados do operador ficam de fora.</p>
    </fieldset> : <p role="alert">Aplique um período válido para exportar o HTML.</p>)}
    <label className="field"><span>Destino</span><select value={destination} onChange={event => setDestination(event.target.value as "local" | "browser")}>
      {canSave && <option value="local">Salvar no ThermoPower</option>}<option value="browser">Baixar pelo navegador</option></select></label>
    {ready && <p className="hint" style={{overflowWrap:"anywhere"}}>{destination === "local" ? preview?.folder : "Pasta de downloads do navegador"} · {preview?.filename}</p>}
    {error && <p role="alert">{error}</p>}
    <div className="modal-actions"><button type="button" className="button ghost" disabled={busy} onClick={close}>Cancelar</button>
    <button type="submit" className="button primary" disabled={busy || !ready}>{busy ? "Gerando…" : destination === "local" ? "Salvar arquivo" : "Baixar arquivo"}</button></div>
  </form></div>;
}
