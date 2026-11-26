import { Panel } from "./ui";

const metrics = [
  ["fetch_attempts", "Total FETCH"], ["discarded_fetches", "Leituras descartadas"],
  ["unknown_responses", "Respostas desconhecidas"], ["reconnect_failures", "Tentativas de reconexão sem sucesso"],
  ["successful_fetches", "FETCH válidos"], ["fetch_timeouts", "Timeouts de FETCH"],
  ["consecutive_fetch_timeouts", "Timeouts consecutivos"], ["reconnect_count", "Reconexões"],
  ["average_fetch_interval_ms", "Intervalo médio entre tentativas (ms)"],
  ["average_successful_rx_interval_ms", "Intervalo médio entre respostas válidas (ms)"],
  ["maximum_gap_ms", "Maior intervalo sem resposta válida (ms)"],
  ["average_query_duration_ms", "Duração média da consulta (ms)"],
  ["last_successful_fetch_at", "Último FETCH válido"],
];
const scanMetrics = [
  ["scheduled_at", "Horário programado"], ["started_at", "Início do ciclo"],
  ["transaction_started_at", "Início da varredura"], ["transaction_finished_at", "Fim da varredura"],
  ["worker_to_loop_ms", "Fim da varredura até processamento (ms)"],
  ["scans_started", "Varreduras iniciadas"], ["scans_complete", "Varreduras completas"],
  ["scans_partial", "Varreduras interrompidas após resposta parcial"],
  ["scans_aborted", "Varreduras interrompidas (total)"], ["successful_queries", "Consultas válidas"],
  ["timeouts", "Timeouts de varredura"], ["invalid_crc", "CRC inválido"], ["retries", "Tentativas de reabertura"],
  ["open_channels", "Canais OPEN"], ["valid_channels", "Canais válidos"],
  ["scan_mean_ms", "Varredura média (ms)"], ["scan_max_ms", "Varredura máxima (ms)"],
  ["scan_p95_ms", "Percentil 95 de varredura (ms)"],
];
const pipelineMetrics = [
  ["last_commit_at", "Horário da última gravação"], ["last_publish_at", "Horário da última publicação"],
  ["last_writer_wait_ms", "Espera pelo gravador (ms)"],
  ["last_commit_ms", "Última gravação do lote (ms)"],
  ["latest_capture_to_commit_ms", "Captura mais recente do lote até a gravação (ms)"],
  ["last_publish_ms", "Publicação nas filas WebSocket (ms)"],
  ["capture_to_publish_ms", "Captura até a publicação (ms)"],
  ["last_alert_evaluation_ms", "Avaliação de alertas (ms)"],
  ["ws_clients", "Clientes WebSocket"], ["ws_queue_max", "Maior fila WebSocket atual"],
  ["ws_drops", "Mensagens descartadas nas filas WebSocket (total)"],
  ["buffered_measurements", "Amostras aguardando gravação"],
  ["last_reading_age_seconds", "Idade da última leitura (s)"],
];

function MetricGrid({ labels, values }: { labels: string[][]; values: Record<string, unknown> }) {
  return <div className="technical-metrics">{labels.filter(([key]) => key in values).map(([key, label]) => {
    const value = values[key];
    return <div key={key}><span>{label}</span><strong>{typeof value === "number"
      ? value.toLocaleString("pt-BR", { maximumFractionDigits: 2 }) : String(value ?? "—")}</strong></div>;
  })}</div>;
}

const seconds = (value?: number) => value == null ? "Aguardando leituras" : `${(value / 1000).toLocaleString("pt-BR", { maximumFractionDigits: 2 })} s`;

export function AcquisitionDiagnostics({ devices }: { devices: any[] }) {
  return <Panel title="Cadência e recuperação das fontes" kicker="DIAGNÓSTICO SOMENTE LEITURA">
    <p className="hint">Estes dados vêm da aquisição em andamento. Nenhuma porta é aberta ou reiniciada ao consultar esta tela.</p>
    {!devices.length && <p>Conecte uma fonte em Tempo real para acompanhar a aquisição.</p>}
    {devices.map((device) => <div className="quality-source" key={device.device_id}>
      <strong>{device.device_name || `Equipamento ${device.device_id}`}</strong>
      <span>{device.connected ? "Este equipamento já está em aquisição pelo ThermoPower." : "Equipamento desconectado."}</span>
      <span>Intervalo configurado: {seconds(device.expected_interval_ms)} · Observado: {seconds(device.observed_interval_ms)}</span>
      {device.cadence_degraded && <strong className="warning-text">Frequência de leitura reduzida</strong>}
      {(device.acquisition_diagnostics || device.pipeline) && <details><summary>Métricas técnicas e última falha</summary>
        {device.acquisition_diagnostics && <MetricGrid
          labels={device.protocol === "wh_xl32_modbus" ? scanMetrics : metrics}
          values={device.acquisition_diagnostics} />}
        {device.pipeline && <MetricGrid labels={pipelineMetrics} values={{...device.pipeline,
          buffered_measurements: device.buffered_measurements, last_reading_age_seconds: device.last_reading_age_seconds}} />}
        {device.recovery?.message && <p>{device.recovery.message}</p>}
        {device.acquisition_diagnostics?.last_failure && <div className="technical-metrics">{Object.entries(device.acquisition_diagnostics.last_failure).map(([key, value]) => <div key={key}><span>{key}</span><code>{String(value ?? "—")}</code></div>)}</div>}
      </details>}
    </div>)}
  </Panel>;
}
