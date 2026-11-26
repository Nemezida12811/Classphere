import {useEffect, useMemo, useState} from "react";
import {comfortApi, type HistoryMetric, type SensorHistory} from "../newRestApiService.tsx";
import "./HistoryChart.css";

const METRICS: { key: HistoryMetric; label: string; unit: string }[] = [
    {key: "comfortIndex", label: "Comfort", unit: "%"},
    {key: "temperature", label: "Temperature", unit: "°C"},
    {key: "humidity", label: "Humidity", unit: "%"},
    {key: "gas", label: "CO₂", unit: " ppm"},
    {key: "light", label: "Lighting", unit: " lx"},
    {key: "sound", label: "Noise", unit: " dB"},
];

const RANGES = [
    {hours: 1, label: "1 h"},
    {hours: 24, label: "24 h"},
    {hours: 24 * 7, label: "7 days"},
    {hours: 24 * 30, label: "30 days"},
];

// Ідеальні діапазони (як у backend comfort.py) — підсвічуються на графіку
const IDEAL: Partial<Record<HistoryMetric, [number, number]>> = {
    temperature: [20, 24],
    humidity: [30, 60],
    gas: [400, 1000],
    light: [300, 1000],
    sound: [0, 50],
};

const W = 1180, H = 320;
const PAD = {top: 20, right: 20, bottom: 36, left: 64};
const REFRESH_MS = 60_000;

function formatTime(iso: string, hours: number) {
    const d = new Date(iso);
    return hours <= 24
        ? d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})
        : d.toLocaleDateString([], {day: "2-digit", month: "2-digit"}) + " " +
          d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
}

function niceTicks(min: number, max: number, count = 5): number[] {
    if (min === max) { min -= 1; max += 1; }
    const raw = (max - min) / count;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= raw) ?? raw;
    const ticks = [];
    for (let v = Math.floor(min / step) * step; v <= max + step / 2; v += step) ticks.push(+v.toFixed(6));
    return ticks;
}

type HistoryChartProps = { deviceId: string };

function HistoryChart({deviceId}: HistoryChartProps) {
    const [hours, setHours] = useState(24);
    const [metric, setMetric] = useState<HistoryMetric>("comfortIndex");
    const [data, setData] = useState<SensorHistory | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [loadedHours, setLoadedHours] = useState<number | null>(null);
    const loading = loadedHours !== hours;
    const [hover, setHover] = useState<number | null>(null);

    useEffect(() => {
        const token = localStorage.getItem("token") || undefined;
        let cancelled = false;
        const load = () => comfortApi.getHistory(deviceId, hours, 200, token)
            .then(res => { if (!cancelled) { setData(res); setError(null); } })
            .catch(err => { if (!cancelled) setError(err.message || "Failed to load history"); })
            .finally(() => { if (!cancelled) setLoadedHours(hours); });

        load();
        const timer = setInterval(load, REFRESH_MS);
        return () => { cancelled = true; clearInterval(timer); };
    }, [deviceId, hours]);

    const meta = METRICS.find(m => m.key === metric)!;
    const points = useMemo(() => data?.points ?? [], [data]);

    const chart = useMemo(() => {
        if (points.length === 0 || !data) return null;
        const t0 = new Date(data.from).getTime(), t1 = new Date(data.to).getTime();
        const values = points.map(p => p[metric]);
        const ideal = IDEAL[metric];
        let lo = Math.min(...values), hi = Math.max(...values);
        if (metric === "comfortIndex") { lo = 0; hi = 100; }
        const ticks = niceTicks(lo, hi);
        const yMin = ticks[0], yMax = ticks[ticks.length - 1];

        const x = (iso: string) => PAD.left + (new Date(iso).getTime() - t0) / (t1 - t0) * (W - PAD.left - PAD.right);
        const y = (v: number) => H - PAD.bottom - (v - yMin) / (yMax - yMin) * (H - PAD.top - PAD.bottom);
        const clampY = (v: number) => y(Math.min(yMax, Math.max(yMin, v)));

        // Розбиваємо лінію на сегменти там, де пристрій довго не надсилав даних
        const times = points.map(p => new Date(p.timestamp).getTime());
        const diffs = times.slice(1).map((t, i) => t - times[i]).sort((a, b) => a - b);
        const median = diffs.length ? diffs[Math.floor(diffs.length / 2)] : 0;
        const gap = Math.max(data.bucketSeconds * 1000 * 2.5, median * 3);
        const segments: typeof points[] = [];
        points.forEach((p, i) => {
            if (i === 0 || times[i] - times[i - 1] > gap) segments.push([]);
            segments[segments.length - 1].push(p);
        });
        const line = (seg: typeof points) =>
            seg.map((p, i) => `${i ? "L" : "M"}${x(p.timestamp).toFixed(1)},${y(p[metric]).toFixed(1)}`).join(" ");
        const path = segments.map(line).join(" ");
        const area = segments.filter(seg => seg.length > 1).map(seg =>
            `${line(seg)} L${x(seg[seg.length - 1].timestamp).toFixed(1)},${H - PAD.bottom} L${x(seg[0].timestamp).toFixed(1)},${H - PAD.bottom} Z`
        ).join(" ");
        const xTicks = Array.from({length: 6}, (_, i) => new Date(t0 + (t1 - t0) * i / 5).toISOString());

        return {x, y, path, area, ticks, xTicks,
            idealBand: ideal ? {top: clampY(ideal[1]), bottom: clampY(ideal[0])} : null};
    }, [points, metric, data]);

    const stat = metric !== "comfortIndex" ? data?.stats?.[metric] : null;
    const hovered = hover !== null ? points[hover] : null;

    const onMove = (e: React.MouseEvent<SVGSVGElement>) => {
        if (!chart || points.length === 0) return;
        const rect = e.currentTarget.getBoundingClientRect();
        const px = (e.clientX - rect.left) / rect.width * W;
        let best = 0;
        points.forEach((p, i) => {
            if (Math.abs(chart.x(p.timestamp) - px) < Math.abs(chart.x(points[best].timestamp) - px)) best = i;
        });
        setHover(best);
    };

    return (
        <section className="history-section">
            <div className="history-toolbar">
                <h3 className="section-label">History:</h3>
                <div className="history-tabs">
                    {RANGES.map(r => (
                        <button key={r.hours}
                                className={`history-tab ${hours === r.hours ? "active" : ""}`}
                                onClick={() => setHours(r.hours)}>{r.label}</button>
                    ))}
                </div>
            </div>

            <div className="history-tabs metric-tabs">
                {METRICS.map(m => (
                    <button key={m.key}
                            className={`history-tab ${metric === m.key ? "active" : ""}`}
                            onClick={() => setMetric(m.key)}>{m.label}</button>
                ))}
            </div>

            <div className={`history-card ${loading && data ? "is-loading" : ""}`}>
                {loading && !data ? (
                    <p className="history-empty loading-advice">Loading history...</p>
                ) : error ? (
                    <p className="history-empty">{error}</p>
                ) : !chart ? (
                    <p className="history-empty">No measurements for this period yet.</p>
                ) : (
                    <>
                        <svg viewBox={`0 0 ${W} ${H}`} className="history-svg"
                             onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
                            <defs>
                                <linearGradient id="historyFill" x1="0" y1="0" x2="0" y2="1">
                                    <stop offset="0%" stopColor="#B266FF" stopOpacity="0.45"/>
                                    <stop offset="100%" stopColor="#B266FF" stopOpacity="0"/>
                                </linearGradient>
                            </defs>

                            {chart.idealBand && (
                                <rect x={PAD.left} width={W - PAD.left - PAD.right}
                                      y={chart.idealBand.top}
                                      height={Math.max(0, chart.idealBand.bottom - chart.idealBand.top)}
                                      className="history-ideal"/>
                            )}

                            {chart.ticks.map(t => (
                                <g key={t}>
                                    <line x1={PAD.left} x2={W - PAD.right} y1={chart.y(t)} y2={chart.y(t)} className="history-grid"/>
                                    <text x={PAD.left - 10} y={chart.y(t) + 5} textAnchor="end" className="history-axis">{t}</text>
                                </g>
                            ))}
                            {chart.xTicks.map((t, i) => (
                                <text key={t} x={chart.x(t)} y={H - 10}
                                      textAnchor={i === 0 ? "start" : i === 5 ? "end" : "middle"}
                                      className="history-axis">{formatTime(t, hours)}</text>
                            ))}

                            <path d={chart.area} fill="url(#historyFill)"/>
                            <path d={chart.path} className="history-line"/>
                            {points.length < 40 && points.map(p => (
                                <circle key={p.timestamp} cx={chart.x(p.timestamp)} cy={chart.y(p[metric])} r={3} className="history-dot"/>
                            ))}

                            {hovered && (
                                <g>
                                    <line x1={chart.x(hovered.timestamp)} x2={chart.x(hovered.timestamp)}
                                          y1={PAD.top} y2={H - PAD.bottom} className="history-cursor"/>
                                    <circle cx={chart.x(hovered.timestamp)} cy={chart.y(hovered[metric])} r={6} className="history-dot active"/>
                                </g>
                            )}
                        </svg>

                        {hovered && (
                            <div className="history-tooltip"
                                 style={(() => {
                                     // біля країв графіка зсуваємо підказку всередину, щоб її не обрізало
                                     const pct = chart.x(hovered.timestamp) / W * 100;
                                     const shift = pct > 85 ? "-100%" : pct < 15 ? "0%" : "-50%";
                                     return {left: `${pct}%`, transform: `translateX(${shift})`};
                                 })()}>
                                <strong>{hovered[metric]}{meta.unit}</strong>
                                <span>{new Date(hovered.timestamp).toLocaleString()}</span>
                            </div>
                        )}
                    </>
                )}
            </div>

            {data && data.count > 0 && (
                <div className="history-summary">
                    {stat && <>
                        <span>Min: <b>{stat.min}{meta.unit}</b></span>
                        <span>Avg: <b>{stat.avg}{meta.unit}</b></span>
                        <span>Max: <b>{stat.max}{meta.unit}</b></span>
                    </>}
                    <span className="history-muted">
                        {data.count} measurements
                        {data.bucketSeconds > 0 && ` · averaged per ${Math.round(data.bucketSeconds / 60) || 1} min`}
                    </span>
                </div>
            )}
        </section>
    );
}

export default HistoryChart;
