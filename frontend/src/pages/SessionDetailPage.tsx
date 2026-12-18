import { AvailabilityDetails } from "../components/AvailabilityOverlay";
import { availabilityDomain } from "../utils/availability";
import { ReadingGapDetails } from "../components/ReadingGapMarkers";
import "./SessionDetailPage.css";
import { ThermalPeak } from "../components/ThermalPeak";
import { EventMarkerLabel, groupChartEvents } from "../components/ResultEvents";
import { SessionSharing } from "../components/SessionSharing";
import { useAuth } from "../auth";
import { SessionAnnotations } from "../components/SessionAnnotations";
import { SessionExportDialog, type ExportChoice, type SessionExportFormat } from "../components/SessionExportDialog";
import { ExportMenu } from "../components/ExportMenu";
import { QualityDetails } from "../components/QualityDetails";
import { SeriesControls, MeasurementTooltip } from "../components/SeriesControls";
import { PeakMarkers } from "../components/PeakMarkers";
import {
  AlertTriangle, ArrowLeft, CheckCircle2, FileImage, Save, Sparkles,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  Brush, ReferenceArea, ReferenceLine, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { api, downloadWithBody, formatDate, formatDuration, parseApiDate } from "../api";
import { Badge, Empty, ErrorNotice, InfoTip, Metric, PageHeader, Panel, Spinner } from "../components/ui";
import {
  CHANNEL_COLORS,
  POWER_COLOR,
  formatElapsedAxis,
  paddedDomain,
  formatMeasureAxis,
  formatTimeAxis,
  mergeIndependentSeries,
  type TimeAxisMode,
} from "../utils/chartPresentation";

const metadataFields = [
  ["product", "Produto"], ["model", "Modelo"], ["sample", "Amostra"], ["code", "Código"],
  ["nominal_voltage", "Tensão nominal"], ["setpoint", "Setpoint"],
  ["responsible", "Responsável"], ["location", "Laboratório / local"], ["project", "Projeto"],
] as const;

function saoPauloInput(value?: string | null): string {
  if (!value) return "";
  if (!/Z$|[+-]\d\d:\d\d$/.test(value)) value = `${value}-03:00`;
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone: "America/Sao_Paulo", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    }).formatToParts(parseApiDate(value)).map((part) => [part.type, part.value]),
  );
  const milliseconds = parseApiDate(value).getMilliseconds();
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}${milliseconds ? `.${String(milliseconds).padStart(3, "0")}` : ""}`;
}

function mergedSeries(preview: any, mode: TimeAxisMode): Array<Record<string, any>> {
  const stream = preview?.series?.[0];
  return mergeIndependentSeries(
    stream?.electrical ?? [],
    stream?.temperatures ?? [],
    mode,
    stream?.session_started_at,
  );
}

function number(value: number | null | undefined, unit = "", decimals = 1): string {
  return value == null ? "—" : `${value.toLocaleString("pt-BR", {
    maximumFractionDigits: decimals, minimumFractionDigits: decimals,
  })}${unit}`;
}

function SessionDetailContent() {
  const { id } = useParams();
  const { user } = useAuth();
  const canOperate = user?.role === "admin" || user?.role === "operator";
  const [officialEditor, setOfficialEditor] = useState(false);
  const [analysisLabel, setAnalysisLabel] = useState("Período oficial");
  const [selectionAnchor, setSelectionAnchor] = useState<number | null>(null);
  const [periodMode, setPeriodMode] = useState("full");
  const [editing, setEditing] = useState(false);
  const [hiddenSeries, setHiddenSeries] = useState<string[]>([]);
  const [exportChannels, setExportChannels] = useState("selected");
  const [includePower, setIncludePower] = useState(true);
  const [selectedAnalysis, setSelectedAnalysis] = useState<any>(null);
  const [appliedPeriod, setAppliedPeriod] = useState<{start: string; end: string} | null>(null);
  const [fullStabilization, setFullStabilization] = useState<any>(null);
  const [session, setSession] = useState<any>(null);
  const [analysis, setAnalysis] = useState<any>(null);
  const [alerts, setAlerts] = useState<any[]>([]);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [timeAxisMode, setTimeAxisMode] = useState<TimeAxisMode>("synchronized");
  const [showOpen, setShowOpen] = useState(false);
  const [metadata, setMetadata] = useState<Record<string, string>>({});
  const [channelNames, setChannelNames] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [saved, setSaved] = useState(false);

  function reportPayload(
    detail = session,
    periodStart = appliedPeriod?.start ?? start,
    periodEnd = appliedPeriod?.end ?? end,
    includeOpen = showOpen,
  ) {
    return {
      start: periodStart, end: periodEnd, timezone: "America/Sao_Paulo",
      title: detail?.name ?? "Ensaio ThermoPower",
      subtitle: "Relatório Técnico de Ensaio Térmico e Elétrico",
      description: detail?.description || null, notes: detail?.notes || null,
      session_ids: [Number(id)], channels: null, include_open_channels: includeOpen,
      include_power: true, include_temperatures: true, include_electrical_details: true,
      include_alerts: true, include_quality: true, include_session_list: true, include_table: true,
      orientation: "landscape", theme: "light", dpi: 180, table_max_rows: 250,
      channel_group_size: 8, sync_tolerance_ms: detail?.sync_tolerance_ms ?? 1500,
      use_device_timestamp: true, interpolation: "none", time_axis_mode: timeAxisMode,
    };
  }

  async function loadAnalysis(
    detail: any,
    periodStart: string,
    periodEnd: string,
    includeOpen = showOpen,
  ) {
    setBusy("Calculando indicadores do período…");
    try {
      const nextAnalysis = await api<any>("/reports/period/preview", {
        method: "POST", body: JSON.stringify(
          reportPayload(detail, periodStart, periodEnd, includeOpen),
        ),
      });
      setAnalysis(nextAnalysis);
      setStart(saoPauloInput(periodStart)); setEnd(saoPauloInput(periodEnd));
      const explicitZone = (value: string) => /Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}-03:00`;
      setAppliedPeriod({ start: explicitZone(periodStart), end: explicitZone(periodEnd) });
      if (periodStart === detail.started_at) setFullStabilization(nextAnalysis.statistics?.temperature?.stabilization);
    } finally {
      setBusy("");
    }
  }

  useEffect(() => {
    setHiddenSeries([]); setExportChannels("selected"); setIncludePower(true); setAnalysis(null); setSelectedAnalysis(null);
    Promise.all([api<any>(`/sessions/${id}`), api<any>("/alerts?page_size=100")])
      .then(([detail, allAlerts]) => {
        const analysisStart = saoPauloInput(detail.analysis_period?.start ?? detail.started_at);
        const analysisEnd = saoPauloInput(detail.analysis_period?.end ?? detail.ended_at ?? new Date().toISOString());
        setPeriodMode(detail.analysis_period ? "official" : "full"); setSelectionAnchor(null); setFullStabilization(null);
        if (detail.analysis_period) setAnalysisLabel(detail.analysis_period.label);
        setSession(detail); setStart(analysisStart); setEnd(analysisEnd);
        setMetadata(detail.metadata ?? {});
        setChannelNames(Object.fromEntries(
          (detail.channels ?? []).map((item: any) => [item.channel, item.name]),
        ));
        setAlerts(allAlerts.items.filter((alert: any) => alert.session_id === Number(id)));
        return loadAnalysis(detail, detail.analysis_period?.start ?? detail.started_at, detail.analysis_period?.end ?? detail.ended_at ?? new Date().toISOString());
      }).catch((reason) => setError(reason.message));
  }, [id]);

  const series = useMemo(
    () => mergedSeries(analysis, timeAxisMode),
    [analysis, timeAxisMode],
  );
  const channels: number[] = analysis?.selected_channels ?? [];
  // Dense lines keep every vertex. Only sparse series need individual SVG circles.
  const pointMarkers = useMemo(() => {
    const keys: string[] = ["active_power_w", ...(analysis?.selected_channels ?? []).map((n: number) => "channel_" + n)];
    return new Set(keys.filter(key => {
      let count = 0;
      for (const row of series) {
        if (Number.isFinite(row[key]) && ++count > 100) return false;
      }
      return count > 0;
    }));
  }, [analysis, series]);
  const selectedChannels = channels.filter(channel => !hiddenSeries.includes(`channel_${channel}`));
  const selectionKey = selectedChannels.join(",");
  useEffect(() => {
    let active = true;
    setSelectedAnalysis(null);
    if (!analysis || !appliedPeriod || selectedChannels.length === channels.length) return;
    const timer = window.setTimeout(() => {
      api<any>("/reports/period/preview", { method: "POST", body: JSON.stringify({ ...reportPayload(), channels: selectedChannels }) })
        .then(value => { if (active) setSelectedAnalysis(value); })
        .catch(reason => { if (active) setError(reason.message); });
    }, 150);
    return () => { active = false; window.clearTimeout(timer); };
  }, [analysis, selectionKey]);
  const statistics = analysis?.statistics;
  const general = statistics?.general ?? {};
  const electrical = statistics?.electrical ?? {};
  const temperature = (selectedChannels.length === channels.length ? statistics : selectedAnalysis?.statistics)?.temperature ?? {};
  const stabilization = fullStabilization ?? temperature.stabilization ?? {};
  const chartSeries = [{ key: "active_power_w", label: "Potência ativa", color: POWER_COLOR }, ...channels.map((channel) => ({ key: `channel_${channel}`, label: analysis?.channel_labels?.[String(channel)] ?? `T${channel}`, color: CHANNEL_COLORS[(channel - 1) % CHANNEL_COLORS.length] }))];
  const operator = session?.operator?.name?.toLocaleLowerCase("pt-BR").includes("demo")
    ? "Operador não informado" : session?.operator?.name ?? "Operador não informado";

  async function refreshAnalysis() {
    if (!start || !end || start >= end) {
      setError("O fim do período analisado deve ser posterior ao início."); return;
    }
    setError("");
    try { await loadAnalysis(session, start, end); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Falha ao analisar o período"); }
  }

  async function updateOpenChannels(includeOpen: boolean) {
    setShowOpen(includeOpen);
    setError("");
    try { await loadAnalysis(session, appliedPeriod?.start ?? start, appliedPeriod?.end ?? end, includeOpen); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Falha ao atualizar canais"); }
  }

  const [retryExport, setRetryExport] = useState<(() => void) | undefined>();

  const [exportFormat, setExportFormat] = useState<SessionExportFormat | null>(null);
  const [exportResult, setExportResult] = useState("");
  async function exportFile(choice: ExportChoice) {
    const kind = choice.format;
    setRetryExport(() => () => setExportFormat(kind));
    setBusy("Preparando arquivo…"); setError(""); setExportResult("");
    try {
      const suffix = ["png", "jpeg"].includes(kind) ? `chart.${kind}` : kind;
      const endpoint = `/reports/period/${suffix}`;
      const selection = choice.offline;
      const body = selection ? {
        start: appliedPeriod?.start, end: appliedPeriod?.end, session_ids: [Number(id)],
        title: choice.name.trim().length >= 2 ? choice.name.trim().slice(0, 180) : "Ensaio ThermoPower",
        output_name: choice.name, destination: choice.destination, channels: selection.channels,
        include_temperatures: Boolean(selection.channels.length), include_power: selection.power,
        include_company_identity: selection.identity,
      } : { ...reportPayload(), channels: exportChannels === "selected" ? selectedChannels : null,
        include_power: includePower, include_electrical_details: includePower,
        output_name: choice.name, destination: choice.destination };
      if (choice.destination === "local") {
        const saved = await api<{path: string}>(endpoint, {method:"POST", body: JSON.stringify(body)});
        setExportResult(`Arquivo salvo em ${saved.path}`);
      } else {
        await downloadWithBody(endpoint, choice.filename, body);
        setExportResult(`Download solicitado: ${choice.filename}`);
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Falha ao gerar o arquivo");
    } finally { setBusy(""); setExportFormat(null); }
  }

  async function saveIdentification() {
    setBusy("Salvando identificação do ensaio…"); setSaved(false);
    try {
      await api(`/sessions/${id}`, {
        method: "PATCH", body: JSON.stringify({ metadata, channel_names: channelNames }),
      });
      setSaved(true); setSession((current: any) => ({ ...current, metadata }));
      await loadAnalysis({ ...session, metadata }, appliedPeriod?.start ?? start, appliedPeriod?.end ?? end);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Falha ao salvar identificação");
    } finally { setBusy(""); }
  }

  function updateFromBrush(range: { startIndex?: number; endIndex?: number }) {
    if (range.startIndex == null || range.endIndex == null || !series.length) return;
    setPeriodMode("custom");
    setSelectionAnchor(null);
    const first = series[range.startIndex];
    const last = series[range.endIndex];
    if (!first || !last) return;
    setStart(saoPauloInput(first.timestamp));
    setEnd(saoPauloInput(last.timestamp));
  }

  const axisTime = (timestamp: string) => timeAxisMode === "real" ? parseApiDate(timestamp).getTime() : (parseApiDate(timestamp).getTime() - parseApiDate(session?.started_at).getTime()) / 1000;
  const availability = analysis?.series?.[0]?.availability ?? [];

  const selectionTime = (value: string) => axisTime(`${value}-03:00`);
  function selectChartPoint(state: any, event?: { target: EventTarget | null }) {
    // Brush clicks bubble through the chart after a drag. They are not a new
    // point selection and must not overwrite the interval chosen with the handles.
    if (event?.target instanceof Element && event.target.closest(".recharts-brush")) return;
    if (periodMode !== "custom" || state?.activeLabel == null) return;
    const value = Number(state.activeLabel);
    const timestamp = (axis: number) => new Date(timeAxisMode === "real" ? axis : parseApiDate(session.started_at).getTime() + axis * 1000).toISOString();
    if (selectionAnchor === null) { setSelectionAnchor(value); setStart(saoPauloInput(timestamp(value))); }
    else { setStart(saoPauloInput(timestamp(Math.min(value, selectionAnchor)))); setEnd(saoPauloInput(timestamp(Math.max(value, selectionAnchor)))); setSelectionAnchor(null); }
  }
  async function saveOfficialPeriod() {
    if (!appliedPeriod) return;
    setBusy("Salvando período oficial…"); setError("");
    const asUtc = (value: string) => /Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}-03:00`;
    try {
      const official = await api(`/sessions/${id}/analysis-period`, { method: "PUT", body: JSON.stringify({ start: asUtc(appliedPeriod.start), end: asUtc(appliedPeriod.end), label: analysisLabel }) });
      setSession((current: any) => ({ ...current, analysis_period: official })); setOfficialEditor(false);
    } catch (reason) { setError((reason as Error).message); } finally { setBusy(""); }
  }

  const periodMillis = (value?: string) => value ? new Date(/Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}-03:00`).getTime() : NaN;
  const draftChanged = periodMillis(start) !== periodMillis(appliedPeriod?.start) || periodMillis(end) !== periodMillis(appliedPeriod?.end);
  const selectionDuration = (periodMillis(end) - periodMillis(start)) / 1000;
  const eventGroups = groupChartEvents(analysis?.annotations ?? [], axisTime, Math.max(1, Number(series.at(-1)?.axisValue) - Number(series[0]?.axisValue)));
  function cancelSelection() {
    setStart(saoPauloInput(appliedPeriod?.start)); setEnd(saoPauloInput(appliedPeriod?.end)); setSelectionAnchor(null);
    if (periodMillis(appliedPeriod?.start) === periodMillis(session.started_at) && periodMillis(appliedPeriod?.end) === periodMillis(session.ended_at)) setPeriodMode("full");
  }
  async function removeOfficialPeriod() {
    setBusy("Removendo período oficial…"); setError("");
    try { await api(`/sessions/${id}/analysis-period`, { method: "DELETE" }); setSession((current: any) => ({ ...current, analysis_period: null })); setOfficialEditor(false); }
    catch (reason) { setError((reason as Error).message); } finally { setBusy(""); }
  }

  if (error && !session) return <ErrorNotice message={error} />;
  if (!session) return <Spinner label="Carregando análise da sessão" />;

  return <>
    <Link to="/sessoes" className="back-link"><ArrowLeft /> Voltar para sessões</Link>
    <PageHeader eyebrow="VISÃO EXECUTIVA DO ENSAIO" title={session.name}
      description={`${operator} · ${session.devices?.map((item: any) => item.device.name).join(" + ") || session.device.name}`}
      actions={<>
        <Link className="button ghost" to="/comparacao">Comparar</Link>
        {canOperate && <button className="button secondary" aria-expanded={editing} onClick={() => { setEditing(!editing); if (!editing) window.setTimeout(() => document.getElementById("session-identification")?.scrollIntoView({ behavior: "smooth" }), 0); }}>Editar informações</button>}
        <ExportMenu disabled={Boolean(busy)} items={[
          { label: "HTML interativo · offline", action: () => setExportFormat("html") },
          { label: "PDF técnico", action: () => setExportFormat("pdf") },
          { label: "Resumo executivo · PDF", action: () => setExportFormat("executive.pdf") },
          { label: "Resumo executivo · PNG", action: () => setExportFormat("executive.png") },
          { label: "XLSX técnico", action: () => setExportFormat("xlsx") },
          { label: "CSV", action: () => setExportFormat("csv") },
          { label: "Imagem do gráfico", action: () => setExportFormat("png") },
        ]} />
      </>} />
    {exportFormat && <SessionExportDialog key={id} scope={analysis && appliedPeriod ? {
      period: `${formatDate(appliedPeriod.start)} → ${formatDate(appliedPeriod.end)}`,
      channels, labels: analysis.channel_labels ?? {},
      selected: exportChannels === "selected" ? selectedChannels : channels,
      power: includePower && !hiddenSeries.includes("active_power_w"),
    } : undefined} sessionId={Number(id)} title={session.name} initial={exportFormat}
      busy={Boolean(busy)} canSave={canOperate} close={() => setExportFormat(null)} submit={exportFile} />}
    {exportResult && <p role="status" style={{overflowWrap:"anywhere"}}>{exportResult}</p>}
    {error && <ErrorNotice message={error} retry={retryExport} sessionId={Number(id)} />}
    {busy && <Spinner label={busy} />}
    <div className="action-bar">
      <label className="field"><span>Canais nos arquivos</span><select value={exportChannels} onChange={event => setExportChannels(event.target.value)}><option value="selected">Somente canais selecionados</option><option value="all">Todos os canais</option></select></label>
      <label className="choice-control"><input type="checkbox" checked={includePower} onChange={event => setIncludePower(event.target.checked)} />Incluir potência nos arquivos</label>
    </div>

    <div className="detail-strip">
      <div><span>STATUS</span><Badge tone={session.status === "finished" ? "success" : "warning"}>{({ finished: "Finalizada", interrupted: "Interrompida", suspended: "Suspensa", interrupted_closed: "Encerrada por interrupção" } as Record<string, string>)[session.status] ?? session.status}</Badge></div>
      <div><span>SESSÃO COMPLETA</span><strong>{formatDate(session.started_at)} → {formatDate(session.ended_at)}</strong></div>
      <div><span>DURAÇÃO TOTAL</span><strong>{formatDuration(general.full_session_duration_seconds ?? session.statistics.duration_seconds)}</strong></div>
      <div><span>PERÍODO ANALISADO</span><strong>{formatDuration(general.analyzed_period_seconds)}</strong></div>
    </div>

    <Panel title="Período de análise" kicker="INDICADORES DO TRECHO APLICADO" className="analysis-window-panel">
      <div className="period-presets" role="radiogroup" aria-label="Período de análise">
        {[["full", "Sessão completa"], ["stable", "Após estabilização sugerida"], ["custom", "Selecionar no gráfico"]].map(([value, label]) => <label key={value}><input type="radio" name="analysis-period" value={value} checked={periodMode === value} disabled={Boolean(busy)} onChange={() => { setPeriodMode(value); setSelectionAnchor(null); if (value === "full") void loadAnalysis(session, session.started_at, session.ended_at ?? new Date().toISOString()).catch((reason) => setError(reason.message)); }} />{label}</label>)}
      </div>
      {periodMode === "stable" && (stabilization.suggested ? <div className="stability-note"><Sparkles /><span>Estabilização sugerida: {formatDate(stabilization.start)}. <InfoTip text="Critério: inclinação ≤ 0,2 °C/min e amplitude ≤ 1,0 °C em janela de 3 min." /></span><button className="button secondary" disabled={Boolean(busy)} onClick={() => void loadAnalysis(session, stabilization.start, session.ended_at ?? new Date().toISOString()).catch((reason) => setError(reason.message))}>Usar este período</button></div> : <p className="hint">Não foi identificada uma janela estável. Use a sessão completa ou escolha um período personalizado.</p>)}
      <p className="applied-period"><strong>Período analisado</strong><span>{formatDate(appliedPeriod?.start)} → {formatDate(appliedPeriod?.end)} · {formatDuration(general.analyzed_period_seconds)}</span></p>
      {periodMode === "custom" && <p className="hint">Marque o início e o fim no gráfico ou ajuste as alças. <a href="#analysis-chart">Ir para a seleção</a>. Os indicadores mudam somente ao aplicar.</p>}
      {session.analysis_period && <div className="official-period"><div><strong>Período oficial: {session.analysis_period.label}</strong><span>{formatDate(session.analysis_period.start)} → {formatDate(session.analysis_period.end)} · {formatDuration((periodMillis(session.analysis_period.end) - periodMillis(session.analysis_period.start)) / 1000)}</span></div><div className="action-bar"><button className="button secondary small" disabled={Boolean(busy)} onClick={() => { setPeriodMode("official"); void loadAnalysis(session, session.analysis_period.start, session.analysis_period.end).catch((reason) => setError(reason.message)); }}>Usar período oficial</button>{canOperate && <><button className="button ghost small" onClick={() => { setOfficialEditor(true); setPeriodMode("custom"); }}>Alterar</button><button className="button danger-outline small" disabled={Boolean(busy)} onClick={() => void removeOfficialPeriod()}>Remover período oficial</button></>}</div></div>}
      {canOperate && <><button className="button ghost small" aria-expanded={officialEditor} disabled={!appliedPeriod || Boolean(busy) || draftChanged} onClick={() => setOfficialEditor(!officialEditor)}>Salvar como período oficial</button>{officialEditor && <form className="action-bar compact-form" onSubmit={(event) => { event.preventDefault(); void saveOfficialPeriod(); }}><label className="field grow"><span>Nome do período oficial</span><input maxLength={120} value={analysisLabel} onChange={(event) => setAnalysisLabel(event.target.value)} autoFocus /></label><button className="button secondary" disabled={Boolean(busy) || !appliedPeriod || draftChanged || !analysisLabel.trim()}>Salvar período aplicado como oficial</button><button type="button" className="button ghost" onClick={() => setOfficialEditor(false)}>Cancelar</button></form>}</>}
    </Panel>

    <div className="metrics-grid six executive-kpis">

      <Metric label="Pico de potência" value={number(electrical.active_power_w?.max, " W", 2)} hint={electrical.peak ? formatElapsedAxis(electrical.peak.elapsed_seconds) : "Sem leitura"} />
      <Metric label="Energia" value={number(electrical.energy_wh, " Wh", 3)} hint="Calculada com os horários reais" help="Energia estimada pela integração da potência medida ao longo do tempo." />
      <Metric label="Temperatura máxima" value={number(temperature.max, " °C", 2)} hint={`${temperature.critical_channel_label ?? "Sem leitura"}${temperature.critical_timestamp ? ` · ${formatDate(temperature.critical_timestamp)}` : ""}`} help="Maior temperatura registrada entre os canais ativos no período." tone="warm" />
      <Metric label="Canal crítico" value={temperature.critical_channel_label ?? "—"} help="Canal com a maior temperatura registrada no período aplicado." />
      <Metric label="ΔT máximo" value={number(temperature.maximum_delta_t?.value_c, " °C", 2)} hint={temperature.maximum_delta_t ? `T${temperature.maximum_delta_t.cold_channel} ↔ T${temperature.maximum_delta_t.hot_channel}` : "Sem pares térmicos"} help="Diferença entre a maior e a menor temperatura observada no mesmo conjunto analisado." />
      <Metric label="Leituras elétricas" value={general.electrical_sample_count ?? 0} hint={String(general.temperature_sample_count ?? 0) + " leituras de temperatura"} />
    </div>

    <QualityDetails sources={general.source_quality} electrical={general.electrical_sample_count} thermal={general.temperature_sample_count}>
      <AvailabilityDetails intervals={availability} /><ReadingGapDetails gaps={analysis?.series?.[0]?.gaps ?? []} />
    </QualityDetails>
    <ThermalPeak peak={temperature.peak} />
    <details className="secondary-metrics"><summary>Mais detalhes dos indicadores</summary><div className="metrics-grid three">
      <Metric label="Potência média" value={number(electrical.active_power_w?.mean, " W", 2)} hint={`P95 ${number(electrical.active_power_w?.p95, " W", 2)}`} help="P95 indica que 95% das leituras ficaram abaixo desse valor." tone="primary" />
    </div></details>

    <div id="analysis-chart"><Panel title="Temperatura + potência" kicker={timeAxisMode === "synchronized" ? "LINHA DO TEMPO COMUM · DOIS EIXOS" : "HORÁRIO REAL · DOIS EIXOS"} actions={<div className="chart-actions"><div className="axis-mode-toggle" aria-label="Modo do eixo de tempo"><button className={timeAxisMode === "synchronized" ? "active" : ""} onClick={() => setTimeAxisMode("synchronized")}>Início da sessão</button><button className={timeAxisMode === "real" ? "active" : ""} onClick={() => setTimeAxisMode("real")}>Horário real</button></div><label><input type="checkbox" checked={showOpen} disabled={Boolean(busy)} onChange={(event) => void updateOpenChannels(event.target.checked)} /> Mostrar canais Open</label><button className="button small ghost" disabled={Boolean(busy)} onClick={() => setExportFormat("png")}><FileImage /> Exportar gráfico</button></div>}>
      <SeriesControls series={chartSeries} hidden={hiddenSeries} onChange={setHiddenSeries} />
      {!series.length ? <Empty title="Nenhuma leitura disponível neste período" text="Ajuste o período ou confirme se as duas fontes registraram dados." /> : <><div className="chart-container tall executive-chart"><ResponsiveContainer width="100%" height="100%"><ComposedChart data={series} onClick={selectChartPoint}><CartesianGrid strokeDasharray="3 3" vertical={false} /><XAxis dataKey="axisValue" type="number" domain={availabilityDomain(series)} minTickGap={35} tickFormatter={(value) => formatTimeAxis(Number(value), timeAxisMode)} /><YAxis includeHidden tickFormatter={formatMeasureAxis} domain={paddedDomain} yAxisId="temperature" unit=" °C" width={64} /><YAxis includeHidden tickFormatter={formatMeasureAxis} domain={paddedDomain} yAxisId="power" orientation="right" unit=" W" width={64} /><Tooltip cursor={{ stroke: "#64748b", strokeDasharray: "4 4" }} content={<MeasurementTooltip rows={series} series={chartSeries.filter((item) => !hiddenSeries.includes(item.key))} formatTime={(value) => formatTimeAxis(value, timeAxisMode)} />} /><Line yAxisId="power" type="linear" hide={hiddenSeries.includes("active_power_w")} dataKey="active_power_w" name="Potência ativa" stroke={POWER_COLOR} strokeWidth={2.7} dot={pointMarkers.has("active_power_w") && { r: 1.5, strokeWidth: 0, fill: POWER_COLOR }} connectNulls isAnimationActive={false} />{channels.map((channel) => <Line key={channel} yAxisId="temperature" type="linear" hide={hiddenSeries.includes(`channel_${channel}`)} dataKey={`channel_${channel}`} name={analysis.channel_labels?.[String(channel)] ?? `T${channel}`} stroke={CHANNEL_COLORS[(channel - 1) % CHANNEL_COLORS.length]} dot={pointMarkers.has("channel_" + channel) && { r: 1.5, strokeWidth: 0, fill: CHANNEL_COLORS[(channel - 1) % CHANNEL_COLORS.length] }} connectNulls isAnimationActive={false} />)}{periodMode === "custom" && <Brush dataKey="axisValue" height={34} travellerWidth={12} stroke="var(--primary)" fill="var(--surface-soft)" tickFormatter={(value) => formatTimeAxis(Number(value), timeAxisMode)} onChange={updateFromBrush} />}{periodMode === "custom" && start && end && <ReferenceArea yAxisId="temperature" x1={selectionTime(start)} x2={selectionTime(end)} fill="var(--primary)" fillOpacity={0.16} stroke="var(--primary)" strokeOpacity={0.5} />}{eventGroups.map((group, index) => <ReferenceLine key={index} yAxisId="temperature" x={group.x} stroke="var(--muted)" strokeOpacity={0.6} strokeDasharray="3 5" label={<EventMarkerLabel events={group.events} index={index} />} />)}<PeakMarkers rows={series} powerKey="active_power_w" channels={selectedChannels.map((channel) => `channel_${channel}`)} /></ComposedChart></ResponsiveContainer></div></>}
      {periodMode === "custom" && <div className="selection-toolbar"><div className="form-grid"><label className="field"><span>Início</span><input type="datetime-local" step="0.001" value={start} onChange={(event) => setStart(event.target.value)} /></label><label className="field"><span>Fim</span><input type="datetime-local" step="0.001" value={end} onChange={(event) => setEnd(event.target.value)} /></label></div><div className="action-bar"><span className="grow" role="status">{selectionAnchor !== null ? "Início marcado. Escolha o fim no gráfico." : selectionDuration > 0 ? `Trecho selecionado · ${formatDuration(selectionDuration)}` : "Selecione um início anterior ao fim."}{draftChanged && " · Ainda não aplicado"}</span><button className="button primary" disabled={Boolean(busy) || !(selectionDuration > 0)} onClick={() => void refreshAnalysis()}>Aplicar período</button><button className="button ghost" onClick={cancelSelection}>Cancelar seleção</button>{canOperate && !draftChanged && <button className="button secondary" onClick={() => { setOfficialEditor(true); document.querySelector(".analysis-window-panel")?.scrollIntoView({ behavior: "smooth" }); }}>Salvar trecho como oficial</button>}</div></div>}
      <p className="hint">{periodMode === "custom" ? "A região sombreada marca a seleção. Aplique para atualizar indicadores e exportações." : "Indicadores e exportações correspondem ao período analisado acima."} Eventos próximos são agrupados; posicione o cursor sobre E1, E2 ou o grupo para ver os detalhes.</p>
    </Panel></div>
    <SessionAnnotations sessionId={Number(id)} initialTime={start} onChange={() => { void loadAnalysis(session, appliedPeriod?.start ?? start, appliedPeriod?.end ?? end).catch((reason) => setError(reason.message)); }} />

    <div className="charts-grid">
      <Panel title="Fontes do ensaio" kicker="RASTREABILIDADE"><div className="instrument-list">{session.devices?.map((item: any) => <div key={`${item.role}-${item.device.id}`}><span>{item.role === "electrical" ? "Fonte elétrica" : item.role === "temperature" ? "Fonte térmica" : "Fonte combinada"}</span><strong>{[item.device.manufacturer, item.device.model].filter(Boolean).join(" ") || item.device.name}</strong><small>{[item.device.serial_number, item.device.port, item.device.baud_rate ? `${item.device.baud_rate} baud` : null].filter(Boolean).join(" · ") || "Identificação de conexão não informada"}</small></div>)}</div></Panel>
      <Panel title="Destaques térmicos" kicker="PERÍODO ANALISADO"><div className="insight-list"><div><span>Canal crítico</span><strong>{temperature.critical_channel_label ?? "—"}</strong></div><div><span>Máxima registrada</span><strong>{number(temperature.critical_value_c, " °C", 2)}</strong></div><div><span>Horário da máxima</span><strong>{formatDate(temperature.critical_timestamp)}</strong></div><div><span>Maior taxa de aquecimento</span><strong>{temperature.greatest_heating_rate ? `T${temperature.greatest_heating_rate.channel} · ${number(temperature.greatest_heating_rate.value_c_per_minute, " °C/min", 2)}` : "—"}</strong></div></div></Panel>
    </div>

    <Panel title="Indicadores por canal" kicker="SOMENTE CANAIS COM LEITURA" actions={<button className="button small ghost" disabled={Boolean(busy)} onClick={() => void updateOpenChannels(!showOpen)}>{showOpen ? "Ocultar Open" : "Mostrar canais Open"}</button>}>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Indicadores por canal"><table className="numeric-table"><thead><tr><th>Canal</th><th>Identificação</th><th>Leituras <InfoTip text="Quantidade de medições recebidas do equipamento de temperatura." /></th><th>Média</th><th>Máx</th><th>Mín</th><th>ΔT <InfoTip text="Diferença entre a maior e a menor temperatura deste canal." /></th><th>Desvio</th><th>P95 <InfoTip text="95% das leituras ficaram abaixo deste valor." /></th></tr></thead><tbody>{(statistics?.channels ?? []).filter((item: any) => selectedChannels.includes(item.channel) && (showOpen || item.count)).map((item: any) => <tr key={item.channel}><td><strong style={{ color: CHANNEL_COLORS[(item.channel - 1) % CHANNEL_COLORS.length] }}>T{item.channel}</strong></td><td>{item.friendly_name || `T${item.channel}`}</td><td>{item.count}</td><td>{number(item.mean, " °C", 2)}</td><td>{number(item.max, " °C", 2)}<ThermalPeak peak={item.peak} /></td><td>{number(item.min, " °C", 2)}</td><td>{number(item.range, " °C", 2)}</td><td>{number(item.standard_deviation, " °C", 2)}</td><td>{number(item.p95, " °C", 2)}</td></tr>)}</tbody></table></div>
    </Panel>

    <div id="session-identification" hidden={!editing || !canOperate}><Panel title="Identificação do ensaio" kicker="CAMPOS OPCIONAIS PARA DOCUMENTOS">
      <div className="form-grid session-metadata-grid">{metadataFields.map(([key, label]) => <label className="field" key={key}><span>{label}</span><input value={metadata[key] ?? ""} onChange={(event) => setMetadata((current) => ({ ...current, [key]: event.target.value }))} /></label>)}</div>
      <label className="field"><span>Observações</span><textarea value={metadata.observations ?? ""} onChange={(event) => setMetadata((current) => ({ ...current, observations: event.target.value }))} /></label>
      <h3 className="subsection-title">Nomes amigáveis das ponteiras</h3>
      <div className="probe-name-grid">{(session.channels ?? []).filter((item: any) => channels.includes(item.channel)).map((item: any) => <label className="field" key={item.channel}><span>T{item.channel}</span><input value={channelNames[item.channel] ?? ""} placeholder={`T${item.channel}`} onChange={(event) => setChannelNames((current) => ({ ...current, [item.channel]: event.target.value }))} /></label>)}</div>
      <div className="report-buttons"><button className="button primary" onClick={() => void saveIdentification()}><Save /> Salvar identificação</button>{saved && <span className="saved-state"><CheckCircle2 /> Informações salvas</span>}</div>
    </Panel>

    </div>

    {canOperate && <SessionSharing sessionId={Number(id)} channels={selectedChannels} includePower={includePower} includeOpen={showOpen} />}
    <Panel title="Alertas da sessão" kicker="QUALIDADE"><div className="alert-list">{alerts.length ? alerts.map((alert) => <div key={alert.id}><AlertTriangle /><div><strong>{alert.metric === "power" ? "Potência" : `Termopar T${alert.channel}`}</strong><span>{number(alert.measured_value, "")} · limite {alert.threshold}</span></div><Badge tone={alert.severity === "critical" ? "danger" : "warning"}>{alert.severity}</Badge><time>{formatDate(alert.timestamp)}</time></div>) : <Empty title="Nenhum alerta nesta sessão" />}</div></Panel>
  </>;
}

export default function SessionDetailPage() {
  const { id } = useParams();
  return <div className="session-results"><SessionDetailContent key={id} /></div>;
}
