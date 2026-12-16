import { useState } from "react";

const intervals = [250, 500, 1000, 2000, 3000, 5000, 10000, 15000, 30000, 60000];

export function useSessionCadence() {
  const [linked, setLinked] = useState(false);
  const [electrical, setElectrical] = useState("");
  const [thermal, setThermal] = useState("");
  return { linked, setLinked, electrical, setElectrical, thermal, setThermal };
}

type Selection = ReturnType<typeof useSessionCadence>;

export function cadencePayload(value: Selection, electrical: boolean, thermal: boolean) {
  const thermalValue = value.linked && electrical ? value.electrical : value.thermal;
  return {
    electrical_interval_ms: electrical && value.electrical ? Number(value.electrical) : undefined,
    thermal_interval_ms: thermal && thermalValue ? Number(thermalValue) : undefined,
  };
}

export function SessionCadence({ value, electrical, thermal }: {
  value: Selection; electrical: boolean; thermal: boolean;
}) {
  if (!electrical && !thermal) return null;
  const shared = electrical && thermal && value.linked;
  const selector = (label: string, current: string, change: (v: string) => void) => (
    <label className="field"><span>{label}</span>
      <select value={current} onChange={(e) => change(e.target.value)}>
        {!shared && <option value="">Usar configuração do equipamento</option>}
        {intervals.map(ms => <option key={ms} value={ms}>{ms < 1000 ? ms + " ms" : ms / 1000 + " s"}</option>)}
      </select>
    </label>
  );
  return <fieldset><legend>Intervalos de aquisição</legend>
    {electrical && thermal && <label><input type="checkbox" checked={value.linked}
      onChange={e => {
        if (e.target.checked && !value.electrical) value.setElectrical(value.thermal || "1000");
        value.setLinked(e.target.checked);
      }} /> Usar o mesmo intervalo nas duas fontes</label>}
    <div className="form-grid">
      {electrical && selector(shared ? "Intervalo das duas fontes" : "Intervalo elétrico", value.electrical, value.setElectrical)}
      {thermal && !shared && selector("Intervalo térmico", value.thermal, value.setThermal)}
    </div>
    <small>{electrical && "GPM-8213: recomendado 1 s. "}{thermal && "WH-XL-32: recomendado 3 s. Cada leitura aguarda a varredura completa dos 32 canais."}</small>
  </fieldset>;
}
