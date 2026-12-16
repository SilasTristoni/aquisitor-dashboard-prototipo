import { useState } from "react";
import type { ChartGap } from "../utils/chartPresentation";
import { formatDate } from "../api";

const PAGE_SIZE = 100;

export function ReadingGapDetails({ gaps }: { gaps: ChartGap[] }) {
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(0);
  const pages = Math.ceil(gaps.length / PAGE_SIZE);
  const current = Math.min(page, pages - 1);
  if (!gaps.length) return null;
  return <details className="chart-gap-details" onToggle={event => {
    setOpen(event.currentTarget.open);
    if (!event.currentTarget.open) setPage(0);
  }}><summary>{gaps.length} lacunas de leitura — ver intervalos</summary>
    <p className="hint">Ausência de dados não comprova desconexão. Os intervalos delimitam leituras, não o instante da falha. Nenhum zero foi acrescentado.</p>
    <ol start={current * PAGE_SIZE + 1}>{open && gaps.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE).map((gap, index) => <li key={index}>{gap.source === "electrical" ? "Potência" : "Temperatura"}{gap.keys ? ` (${gap.keys.join(", ")})` : ""}: {formatDate(gap.after)} até {formatDate(gap.before)}</li>)}</ol>
    {open && pages > 1 && <div className="action-bar">
      <button type="button" className="button small ghost" disabled={current === 0} onClick={() => setPage(current - 1)}>Anterior</button>
      <span>Página {current + 1} de {pages}</span>
      <button type="button" className="button small ghost" disabled={current + 1 >= pages} onClick={() => setPage(current + 1)}>Próxima</button>
    </div>}
  </details>;
}
