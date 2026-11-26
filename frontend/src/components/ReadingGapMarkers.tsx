import { useState } from "react";
import { createPortal } from "react-dom";
import { ReferenceArea } from "recharts";
import { parseUtcTimestamp, type ChartGap } from "../utils/chartPresentation";
import type { AvailabilityInterval } from "../utils/availability";
import { formatDate } from "../api";

export function ReadingGapMarkers({ gaps, axisTime, intervals = [] }: {
  gaps: ChartGap[]; axisTime: (timestamp: string) => number; intervals?: AvailabilityInterval[];
}) {
  const [hover, setHover] = useState<{ label: string; x: number; y: number }>();
  const additional = intervals.filter(item => !gaps.some(gap => gap.source === "electrical" &&
    parseUtcTimestamp(gap.after) < parseUtcTimestamp(item.end ?? item.confirmed_until) && parseUtcTimestamp(gap.before) > parseUtcTimestamp(item.start)));
  const visible: ChartGap[] = [...gaps, ...additional.map(item => ({ source: item.source, after: item.start, before: item.end ?? item.confirmed_until }))];
  return <>{visible.map((gap, index) => {
    const start = parseUtcTimestamp(gap.after);
    const end = parseUtcTimestamp(gap.before);
    const confirmed = gap.source === "electrical" && intervals.some(item =>
      parseUtcTimestamp(item.start) < end && parseUtcTimestamp(item.end ?? item.confirmed_until) > start);
    const label = `${gap.keys ? "Sem medição válida" : "Sem aquisição"} entre ${formatDate(gap.after)} e ${formatDate(gap.before)}. Duração: ${((end - start) / 1000).toLocaleString("pt-BR")} s. Fonte ${gap.source === "thermal" ? "térmica" : "elétrica"}${gap.keys ? " (" + gap.keys.join(", ") + ")" : ""}. ${confirmed ? "Há desconexão confirmada neste intervalo." : "Causa não identificada."}`;
    return <ReferenceArea key={index} yAxisId={gap.source === "electrical" ? "power" : "temperature"}
      x1={axisTime(gap.after)} x2={axisTime(gap.before)} shape={({ x, y, width, height }) =>
        <rect x={x} y={y} width={width} height={height} fill="transparent" className="gap-hit" aria-label={label}
          onPointerMove={event => setHover({ label, x: event.clientX, y: event.clientY })}
          onPointerLeave={() => setHover(undefined)} />} />;
  })}
    {hover && createPortal(<div role="tooltip" className="gap-tooltip"
      style={{ left: Math.max(8, Math.min(hover.x + 12, window.innerWidth - 286)),
        top: Math.max(8, Math.min(hover.y + 12, window.innerHeight - 120)) }}>{hover.label}</div>, document.body)}
  </>;
}

export function ReadingGapDetails({ gaps }: { gaps: ChartGap[] }) {
  if (!gaps.length) return null;
  return <details className="chart-gap-details"><summary>{gaps.length} lacunas de leitura — ver intervalos</summary>
    <p className="hint">Ausência de dados não comprova desconexão. Os intervalos delimitam leituras, não o instante da falha. Nenhum zero foi acrescentado.</p>
    <ol>{gaps.map((gap, index) => <li key={index}>{gap.source === "electrical" ? "Potência" : "Temperatura"}{gap.keys ? ` (${gap.keys.join(", ")})` : ""}: {formatDate(gap.after)} até {formatDate(gap.before)}</li>)}</ol>
  </details>;
}
