import { formatDate } from "../api";
import type { AvailabilityInterval } from "../utils/availability";

export function AvailabilityDetails({ intervals }: { intervals: AvailabilityInterval[] }) {
  if (!intervals.length) return null;
  return <div className="availability-details">
    {intervals.length > 0 && <details><summary>{intervals.length} intervalos confirmados — ver detalhes</summary>
      <ol>{intervals.map((item, index) => <li key={index}>{formatDate(item.start)} até {formatDate(item.end ?? item.confirmed_until)} · {item.end_reason === "reading_resumed" ? "retorno com leitura válida" : item.end_reason === "paused" ? "referência encerrada antes da pausa" : "limitado à última confirmação observada"}</li>)}</ol>
    </details>}
  </div>;
}
