import { useEffect, useRef, useState } from 'react';
import * as echarts from 'echarts';
import { Activity, Clock, Loader2, Moon, PhoneOff, X, Zap } from 'lucide-react';
import { apiClient, errorMessage, type InsightsResult } from '../lib/api';
import {
  cardClass,
  dangerAlertClass,
  inputClass,
  primaryButton,
  secondaryButton,
  tableBodyRowClass,
  tableHeadRowClass,
  tableWrapClass,
} from '../lib/ui';
import {
  buildTimeRangeParams,
  formatLocalRangeLabel,
  TimeRangeInputs,
} from './TimeRangeInputs';

function useEChart(option: echarts.EChartsCoreOption | null, onClickBar?: (name: string) => void) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el || !option) return;
    const chart = echarts.init(el);
    chart.setOption(option);
    if (onClickBar) {
      chart.on('click', (params) => {
        if (typeof params.name === 'string') {
          onClickBar(params.name);
        }
      });
    }
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(el);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [option, onClickBar]);

  return ref;
}

export function AnalyticsCharts({
  caseId,
  initialSubscriber = '',
  initialStartTime = '',
  initialEndTime = '',
  onTimeRangeChange,
  onInspectSubscriber,
}: {
  caseId: string;
  initialSubscriber?: string;
  initialStartTime?: string;
  initialEndTime?: string;
  onTimeRangeChange?: (startTime: string, endTime: string) => void;
  onInspectSubscriber?: (sub: string) => void;
}) {
  const [subscriber, setSubscriber] = useState(initialSubscriber);
  const [startTime, setStartTime] = useState(initialStartTime);
  const [endTime, setEndTime] = useState(initialEndTime);
  const [gapHours, setGapHours] = useState(12);
  const [shortSec, setShortSec] = useState(15);
  const [selectedHour, setSelectedHour] = useState<string | null>(null);
  const [insights, setInsights] = useState<InsightsResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  function updateTimeRange(nextStart: string, nextEnd: string) {
    setStartTime(nextStart);
    setEndTime(nextEnd);
    onTimeRangeChange?.(nextStart, nextEnd);
  }

  async function load(opts?: {
    subscriber?: string;
    startTime?: string;
    endTime?: string;
  }) {
    setLoading(true);
    setError('');
    setSelectedHour(null);
    const targetSub = (opts?.subscriber ?? subscriber).trim();
    const targetStart = opts?.startTime ?? startTime;
    const targetEnd = opts?.endTime ?? endTime;
    try {
      const timeParams = buildTimeRangeParams(targetStart, targetEnd);
      const { data } = await apiClient.get<InsightsResult>(
        `/cases/${caseId}/analytics/insights`,
        {
          params: {
            ...(targetSub ? { subscriber_id: targetSub } : {}),
            ...timeParams,
            gap_hours: gapHours,
            short_call_sec: shortSec,
          },
        },
      );
      setInsights(data);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load({
      subscriber: initialSubscriber,
      startTime: initialStartTime,
      endTime: initialEndTime,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [caseId]);

  const hourlyOption: echarts.EChartsCoreOption | null = insights
    ? {
        animationDuration: 650,
        animationEasing: 'cubicOut',
        animationDelay: (idx: number) => idx * 18,
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
        legend: {
          top: 0,
          left: 'center',
          data: ['CDR', 'IPDR', 'Tower'],
          textStyle: { color: '#94a3b8' },
        },
        grid: { left: 44, right: 16, top: 44, bottom: 32 },
        xAxis: {
          type: 'category',
          data: insights.hourly_activity.map((h) => h.label),
          axisLabel: { color: '#94a3b8', fontSize: 10 },
        },
        yAxis: {
          type: 'value',
          axisLabel: { color: '#94a3b8' },
          splitLine: { lineStyle: { color: 'rgba(148,163,184,0.15)' } },
        },
        series: [
          {
            name: 'CDR',
            type: 'bar',
            stack: 'total',
            data: insights.hourly_activity.map((h) => ({
              value: h.cdr_count,
              itemStyle: { color: h.is_night ? '#f59e0b' : '#3b82f6' },
            })),
          },
          {
            name: 'IPDR',
            type: 'bar',
            stack: 'total',
            itemStyle: { color: '#10b981' },
            data: insights.hourly_activity.map((h) => h.ipdr_count),
          },
          {
            name: 'Tower',
            type: 'bar',
            stack: 'total',
            itemStyle: { color: '#8b5cf6' },
            data: insights.hourly_activity.map((h) => h.tower_count),
          },
        ],
      }
    : null;

  const durationOption: echarts.EChartsCoreOption | null = insights
    ? {
        animationDuration: 600,
        animationEasing: 'cubicOut',
        tooltip: { trigger: 'axis' },
        grid: { left: 44, right: 16, top: 20, bottom: 28 },
        xAxis: {
          type: 'category',
          data: insights.duration_buckets.map((b) => b.bucket),
          axisLabel: { color: '#94a3b8' },
        },
        yAxis: {
          type: 'value',
          axisLabel: { color: '#94a3b8' },
          splitLine: { lineStyle: { color: 'rgba(148,163,184,0.15)' } },
        },
        series: [
          {
            name: 'Calls',
            type: 'bar',
            data: insights.duration_buckets.map((b, idx) => ({
              value: b.count,
              itemStyle: { color: idx === 0 ? '#ef4444' : '#0ea5e9', borderRadius: [4, 4, 0, 0] },
            })),
          },
        ],
      }
    : null;

  const ipdrOption: echarts.EChartsCoreOption | null = insights
    ? {
        animationDuration: 650,
        animationEasing: 'cubicOut',
        tooltip: { trigger: 'item' },
        legend: { bottom: 0, textStyle: { color: '#94a3b8' } },
        series: [
          {
            name: 'Sessions',
            type: 'pie',
            center: ['50%', '44%'],
            radius: ['40%', '68%'],
            label: { color: '#cbd5e1', fontSize: 11 },
            data: insights.ipdr_protocols.map((p) => ({
              name: p.protocol,
              value: p.session_count,
            })),
          },
        ],
      }
    : null;

  const hourlyRef = useEChart(hourlyOption, (hourLabel) => {
    setSelectedHour((prev) => (prev === hourLabel ? null : hourLabel));
  });
  const durationRef = useEChart(durationOption);
  const ipdrRef = useEChart(ipdrOption);

  const selectedHourRow =
    selectedHour && insights
      ? insights.hourly_activity.find((h) => h.label === selectedHour)
      : null;

  return (
    <div className="tt-enter space-y-5">
      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void load();
        }}
        className={`${cardClass} space-y-3`}
      >
        <div className="grid gap-3 md:grid-cols-3 md:items-end">
          <label className="text-xs font-medium text-slate-600 dark:text-slate-300">
            Subscriber (optional — blank = whole case)
            <input
              className={`${inputClass} mt-1 font-mono`}
              placeholder="Subscriber identifier"
              value={subscriber}
              onChange={(e) => setSubscriber(e.target.value)}
            />
          </label>
          <TimeRangeInputs
            startTime={startTime}
            endTime={endTime}
            onStartChange={(val) => updateTimeRange(val, endTime)}
            onEndChange={(val) => updateTimeRange(startTime, val)}
          />
        </div>
        <div className="grid gap-3 md:grid-cols-3 md:items-end">
          <label className="text-xs font-medium text-slate-600 dark:text-slate-300">
            Silent gap threshold (hours)
            <input
              className={`${inputClass} mt-1 tabular-nums`}
              type="number"
              min={1}
              max={720}
              value={gapHours}
              onChange={(e) => setGapHours(Number(e.target.value))}
            />
          </label>
          <label className="text-xs font-medium text-slate-600 dark:text-slate-300">
            Short call threshold (sec)
            <input
              className={`${inputClass} mt-1 tabular-nums`}
              type="number"
              min={1}
              max={120}
              value={shortSec}
              onChange={(e) => setShortSec(Number(e.target.value))}
            />
          </label>
          <div className="flex flex-wrap gap-2">
            <button className={`${primaryButton} flex-1`} disabled={loading}>
              {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Activity className="h-4 w-4" />}
              {loading ? 'Loading…' : 'Refresh insights'}
            </button>
            {(startTime || endTime) && (
              <button
                type="button"
                className={secondaryButton}
                onClick={() => {
                  updateTimeRange('', '');
                  void load({ startTime: '', endTime: '' });
                }}
              >
                <X className="h-3.5 w-3.5" />
                Clear time
              </button>
            )}
            {subscriber && (
              <button
                type="button"
                className={secondaryButton}
                onClick={() => {
                  setSubscriber('');
                  void load({ subscriber: '' });
                }}
              >
                All
              </button>
            )}
          </div>
        </div>
        {(startTime || endTime) && (
          <div className="flex flex-wrap items-center gap-2 border-t border-slate-200/70 pt-2.5 text-xs text-slate-600 dark:border-slate-800 dark:text-slate-300">
            <span className="rounded-full border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-0.5 font-mono text-[11px] font-medium text-cyan-700 dark:text-cyan-300">
              Time filter (local): {formatLocalRangeLabel(startTime, endTime)}
            </span>
            <span className="text-slate-500">Converted to UTC when querying charts and pattern detectors.</span>
          </div>
        )}
      </form>

      {insights && (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className={cardClass}>
              <div className="flex items-center justify-between text-xs text-slate-500">
                <span>Night CDRs ({insights.night_activity.window_label})</span>
                <Moon className="h-4 w-4 text-amber-500" />
              </div>
              <div className="mt-2 text-2xl font-bold tabular-nums text-amber-500">
                {insights.night_activity.night_cdr_count}{' '}
                <span className="text-xs font-normal text-slate-500">
                  ({insights.night_activity.night_share_pct}% of {insights.night_activity.total_cdr_count})
                </span>
              </div>
            </div>
            <div className={cardClass}>
              <div className="flex items-center justify-between text-xs text-slate-500">
                <span>Silent periods (&ge; {gapHours}h)</span>
                <PhoneOff className="h-4 w-4 text-sky-500" />
              </div>
              <div className="mt-2 text-2xl font-bold tabular-nums text-sky-500">{insights.silent_periods.length}</div>
            </div>
            <div className={cardClass}>
              <div className="flex items-center justify-between text-xs text-slate-500">
                <span>Short-call bursts (&lt; {shortSec}s)</span>
                <Zap className="h-4 w-4 text-rose-500" />
              </div>
              <div className="mt-2 text-2xl font-bold tabular-nums text-rose-500">{insights.short_duration_bursts.length}</div>
            </div>
            <div className={cardClass}>
              <div className="flex items-center justify-between text-xs text-slate-500">
                <span>Call categories</span>
                <Clock className="h-4 w-4 text-emerald-500" />
              </div>
              <div className="mt-2 flex flex-wrap gap-1.5 text-xs font-medium">
                {insights.call_types.slice(0, 3).map((c) => (
                  <span key={c.call_type} className="rounded-md bg-slate-100 px-2 py-0.5 tabular-nums dark:bg-slate-800">
                    {c.call_type}: {c.count}
                  </span>
                ))}
                {insights.call_types.length === 0 && <span className="text-slate-500">None</span>}
              </div>
            </div>
          </div>

          <div className={cardClass}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="font-semibold">Hourly activity (IST, night 22:00–06:00 highlighted in amber)</h3>
                <p className="text-xs text-slate-500">Click any hour bar to inspect its breakdown.</p>
              </div>
              {selectedHourRow && (
                <div className="rounded-lg border border-sky-500/30 bg-sky-500/10 px-3 py-1.5 text-xs tabular-nums">
                  <strong>{selectedHourRow.label} IST:</strong> {selectedHourRow.cdr_count} CDR · {selectedHourRow.ipdr_count} IPDR · {selectedHourRow.tower_count} Tower
                </div>
              )}
            </div>
            <div ref={hourlyRef} className="mt-3 h-72 w-full" />
          </div>

          <div className="grid gap-5 lg:grid-cols-2">
            <div className={cardClass}>
              <h3 className="font-semibold">Call duration distribution</h3>
              <div ref={durationRef} className="mt-3 h-64 w-full" />
            </div>
            <div className={cardClass}>
              <h3 className="font-semibold">IPDR protocol breakdown</h3>
              {insights.ipdr_protocols.length === 0 ? (
                <p className="mt-4 text-sm text-slate-500">No IPDR sessions in scope.</p>
              ) : (
                <div ref={ipdrRef} className="mt-3 h-64 w-full" />
              )}
            </div>
          </div>

          <div className="grid gap-5 lg:grid-cols-2">
            <div className={cardClass}>
              <h3 className="font-semibold">Silent-period / blackout gaps</h3>
              <p className="mt-1 text-xs text-slate-500">Longest intervals with zero recorded activity.</p>
              {insights.silent_periods.length === 0 ? (
                <p className="mt-3 text-sm text-slate-500">No gaps exceeding {gapHours} hours detected.</p>
              ) : (
                <div className={`mt-3 max-h-72 ${tableWrapClass}`}>
                  <table className="w-full text-left text-xs tabular-nums">
                    <thead>
                      <tr className={tableHeadRowClass}>
                        <th className="px-3 py-2">Subscriber</th>
                        <th className="px-3 py-2">Gap</th>
                        <th className="px-3 py-2">From → To (UTC)</th>
                        <th className="px-3 py-2">Sources</th>
                      </tr>
                    </thead>
                    <tbody>
                      {insights.silent_periods.map((gap, idx) => (
                        <tr key={`${gap.subscriber_id}-${idx}`} className={tableBodyRowClass}>
                          <td className="px-3 py-2 font-mono">
                            {onInspectSubscriber ? (
                              <button
                                type="button"
                                className="text-sky-600 hover:underline dark:text-sky-400"
                                onClick={() => onInspectSubscriber(gap.subscriber_id)}
                              >
                                {gap.subscriber_id}
                              </button>
                            ) : gap.subscriber_id}
                          </td>
                          <td className="px-3 py-2 font-semibold text-sky-600 dark:text-sky-400">{gap.duration_hours}h</td>
                          <td className="px-3 py-2">{gap.start_utc.slice(0, 16)} → {gap.end_utc.slice(0, 16)}</td>
                          <td className="px-3 py-2 font-mono">{gap.before_dataset}:{gap.before_ref.source_row_num} → {gap.after_dataset}:{gap.after_ref.source_row_num}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className={cardClass}>
              <h3 className="font-semibold">Repeated short-duration call bursts</h3>
              <p className="mt-1 text-xs text-slate-500">3+ calls under {shortSec}s within a 30-minute window.</p>
              {insights.short_duration_bursts.length === 0 ? (
                <p className="mt-3 text-sm text-slate-500">No short-call bursts detected.</p>
              ) : (
                <div className={`mt-3 max-h-72 ${tableWrapClass}`}>
                  <table className="w-full text-left text-xs tabular-nums">
                    <thead>
                      <tr className={tableHeadRowClass}>
                        <th className="px-3 py-2">Subscriber</th>
                        <th className="px-3 py-2">Short calls</th>
                        <th className="px-3 py-2">Window (UTC)</th>
                        <th className="px-3 py-2">Refs</th>
                      </tr>
                    </thead>
                    <tbody>
                      {insights.short_duration_bursts.map((burst, idx) => (
                        <tr key={`${burst.subscriber_id}-${idx}`} className={tableBodyRowClass}>
                          <td className="px-3 py-2 font-mono">{burst.subscriber_id}</td>
                          <td className="px-3 py-2 font-semibold text-rose-600 dark:text-rose-400">{burst.call_count}</td>
                          <td className="px-3 py-2">{burst.window_start_utc.slice(0, 16)} → {burst.window_end_utc.slice(11, 16)}</td>
                          <td className="px-3 py-2 font-mono">{burst.source_refs.map((r) => `r${r.source_row_num}`).join(', ')}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>

          <ul className="list-disc space-y-1 pl-5 text-xs text-slate-500">
            {insights.limitations.map((item) => <li key={item}>{item}</li>)}
          </ul>
        </>
      )}
    </div>
  );
}
