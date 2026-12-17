import { useEffect, useState, type FormEvent } from 'react';
import {
  AlertTriangle,
  Clock,
  Globe,
  Loader2,
  MapPin,
  Moon,
  Network,
  Phone,
  Search,
  Smartphone,
  Sun,
  UserCheck,
} from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type RoutineBaseSummary,
  type SuspectProfileResult,
  type TopEntitiesResult,
} from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  inputClass,
  primaryButton,
  subCardClass,
  tableBodyRowClass,
  tableHeadRowClass,
  tableWrapClass,
  warnBannerClass,
} from '../lib/ui';
import { EvidenceRowInspector } from './EvidenceRowInspector';
import { buildTimeRangeParams, TimeRangeInputs } from './TimeRangeInputs';

function RoutineBaseCard({
  caseId,
  title,
  subtitle,
  isNight,
  base,
}: {
  caseId: string;
  title: string;
  subtitle: string;
  isNight: boolean;
  base: RoutineBaseSummary;
}) {
  const primary = base.primary_tower;
  return (
    <div className={cardClass}>
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-2 font-semibold">
            {isNight ? (
              <Moon className="h-4 w-4 text-indigo-400" />
            ) : (
              <Sun className="h-4 w-4 text-amber-400" />
            )}
            <h3>{title}</h3>
          </div>
          <p className="mt-0.5 font-mono text-[11px] text-slate-500">
            {base.window_label} · {subtitle}
          </p>
        </div>
        <span className="rounded bg-slate-500/15 px-2 py-0.5 font-mono text-[11px] tabular-nums text-slate-600 dark:text-slate-300">
          {base.total_hits} hits
        </span>
      </div>

      {!primary ? (
        <p className="mt-4 text-sm text-slate-500">
          No tower or CDR cell observations recorded in this IST window.
        </p>
      ) : (
        <div className="mt-4 space-y-3">
          <div className={subCardClass}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-mono text-base font-bold text-cyan-600 dark:text-cyan-300">
                {primary.cell_id}
              </span>
              <span className="rounded-full bg-cyan-500/15 px-2.5 py-0.5 font-mono text-xs font-semibold tabular-nums text-cyan-700 dark:text-cyan-300">
                {primary.share_pct}% ({primary.hit_count} / {base.total_hits})
              </span>
            </div>
            <p className="mt-1.5 text-xs text-slate-600 dark:text-slate-300">
              {primary.site_address || 'Site address unavailable'}
              {primary.operator ? ` · ${primary.operator}` : ''}
              {primary.verification_status ? ` · ${primary.verification_status}` : ''}
            </p>
            {primary.latitude != null && primary.longitude != null && (
              <p className="mt-1 font-mono text-[11px] text-slate-500">
                Approx. tower: {primary.latitude.toFixed(4)}, {primary.longitude.toFixed(4)}
              </p>
            )}
            {primary.source_refs[0] && (
              <div className="mt-2">
                <EvidenceRowInspector
                  caseId={caseId}
                  fileId={primary.source_refs[0].file_id}
                  rowNum={primary.source_refs[0].source_row_num}
                />
              </div>
            )}
          </div>

          {base.top_towers.length > 1 && (
            <div className="space-y-1 text-xs">
              <div className="font-mono text-[10px] uppercase tracking-wider text-slate-500">
                Other active towers in window
              </div>
              {base.top_towers.slice(1).map((alt) => (
                <div
                  key={alt.cell_id}
                  className="flex items-center justify-between rounded border border-slate-200/70 px-2.5 py-1.5 dark:border-slate-800"
                >
                  <span className="font-mono">
                    {alt.cell_id}
                    {alt.site_address ? ` · ${alt.site_address}` : ''}
                  </span>
                  <span className="font-mono tabular-nums text-slate-500">
                    {alt.share_pct}% ({alt.hit_count})
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function SuspectProfilePanel({
  caseId,
  initialSubscriber = '',
  initialStartTime = '',
  initialEndTime = '',
  onOpenView,
}: {
  caseId: string;
  initialSubscriber?: string;
  initialStartTime?: string;
  initialEndTime?: string;
  onOpenView: (
    view: 'map' | 'graph' | 'timeline' | 'cdr',
    subscriberId: string,
  ) => void;
}) {
  const [subscriber, setSubscriber] = useState(initialSubscriber);
  const [startTime, setStartTime] = useState(initialStartTime);
  const [endTime, setEndTime] = useState(initialEndTime);
  const [suggestions, setSuggestions] = useState<TopEntitiesResult>({
    subscribers: [],
    cells: [],
  });
  const [profile, setProfile] = useState<SuspectProfileResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  async function loadProfile(targetSub: string) {
    const clean = targetSub.trim();
    if (!clean) {
      setError('Enter or select a subscriber identifier to build a 360° profile.');
      return;
    }
    setLoading(true);
    setError('');
    try {
      const params = buildTimeRangeParams(startTime, endTime);
      const { data } = await apiClient.get<SuspectProfileResult>(
        `/cases/${caseId}/analytics/suspect-profile`,
        { params: { ...params, subscriber_id: clean } },
      );
      setProfile(data);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    apiClient
      .get<TopEntitiesResult>(`/cases/${caseId}/analytics/top-entities`)
      .then(({ data }) => {
        setSuggestions(data);
        if (!initialSubscriber && data.subscribers.length > 0 && !subscriber) {
          const first = data.subscribers[0];
          setSubscriber(first);
          void loadProfile(first);
        }
      })
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [caseId]);

  useEffect(() => {
    if (initialSubscriber) {
      setSubscriber(initialSubscriber);
      void loadProfile(initialSubscriber);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [caseId, initialSubscriber]);

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    void loadProfile(subscriber);
  }

  return (
    <div className="tt-enter space-y-5">
      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}

      <form onSubmit={handleSubmit} className={`${cardClass} space-y-3`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-semibold">
            <UserCheck className="h-4 w-4 text-cyan-500" />
            <h2>360° Suspect Dossier &amp; Routine Base Inference</h2>
          </div>
          <span className="font-mono text-[11px] text-slate-500">
            Unified CDR + IPDR + Tower + Hardware + Alert Snapshot
          </span>
        </div>

        <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-4">
          <label className="text-xs font-medium text-slate-600 dark:text-slate-300">
            Target subscriber (MSISDN)
            <input
              className={`${inputClass} mt-1 font-mono`}
              required
              maxLength={50}
              placeholder="+919876543210"
              value={subscriber}
              onChange={(e) => setSubscriber(e.target.value)}
            />
          </label>
          <TimeRangeInputs
            startTime={startTime}
            endTime={endTime}
            onStartChange={setStartTime}
            onEndChange={setEndTime}
          />
          <button className={`${primaryButton} self-end`} disabled={loading}>
            {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
            {loading ? 'Profiling…' : 'Build 360° Profile'}
          </button>
        </div>

        {suggestions.subscribers.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-200/70 pt-2.5 text-xs dark:border-slate-800">
            <span className="text-slate-500">Quick select:</span>
            {suggestions.subscribers.map((item) => (
              <button
                key={item}
                type="button"
                className={compactSecondaryButton}
                onClick={() => {
                  setSubscriber(item);
                  void loadProfile(item);
                }}
              >
                {item}
              </button>
            ))}
          </div>
        )}
      </form>

      {profile && (
        <>
          <div className={cardClass}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="font-mono text-xs uppercase tracking-wider text-cyan-600 dark:text-cyan-400">
                  Target Profile
                </div>
                <h3 className="mt-0.5 font-mono text-xl font-bold">{profile.subscriber_id}</h3>
                {profile.summary.first_seen_utc && (
                  <p className="mt-0.5 font-mono text-xs text-slate-500">
                    Active span: {profile.summary.first_seen_utc} → {profile.summary.last_seen_utc}
                  </p>
                )}
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className={compactSecondaryButton}
                  onClick={() => onOpenView('map', profile.subscriber_id)}
                >
                  <MapPin className="h-3.5 w-3.5 text-emerald-500" /> Tower Map
                </button>
                <button
                  type="button"
                  className={compactSecondaryButton}
                  onClick={() => onOpenView('graph', profile.subscriber_id)}
                >
                  <Network className="h-3.5 w-3.5 text-cyan-500" /> Link Graph
                </button>
                <button
                  type="button"
                  className={compactSecondaryButton}
                  onClick={() => onOpenView('timeline', profile.subscriber_id)}
                >
                  <Clock className="h-3.5 w-3.5 text-sky-500" /> Timeline
                </button>
                <button
                  type="button"
                  className={compactSecondaryButton}
                  onClick={() => onOpenView('cdr', profile.subscriber_id)}
                >
                  <Phone className="h-3.5 w-3.5 text-blue-500" /> CDR Contacts
                </button>
              </div>
            </div>

            <div className="mt-4 grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
              <div className={subCardClass}>
                <div className="font-mono text-[10px] uppercase text-slate-500">CDR Records</div>
                <div className="mt-1 text-xl font-bold tabular-nums">{profile.summary.cdr_count}</div>
              </div>
              <div className={subCardClass}>
                <div className="font-mono text-[10px] uppercase text-slate-500">IPDR Sessions</div>
                <div className="mt-1 text-xl font-bold tabular-nums">{profile.summary.ipdr_count}</div>
              </div>
              <div className={subCardClass}>
                <div className="font-mono text-[10px] uppercase text-slate-500">Tower Hits</div>
                <div className="mt-1 text-xl font-bold tabular-nums">{profile.summary.tower_count}</div>
              </div>
              <div className={subCardClass}>
                <div className="font-mono text-[10px] uppercase text-slate-500">Contacts / Cells</div>
                <div className="mt-1 text-xl font-bold tabular-nums">
                  {profile.summary.unique_contacts} / {profile.summary.unique_cells}
                </div>
              </div>
              <div className={subCardClass}>
                <div className="font-mono text-[10px] uppercase text-slate-500">IMEIs Linked</div>
                <div className="mt-1 text-xl font-bold tabular-nums">{profile.summary.imei_count}</div>
              </div>
              <div className={subCardClass}>
                <div className="font-mono text-[10px] uppercase text-slate-500">Night CDR Share</div>
                <div className="mt-1 text-xl font-bold tabular-nums text-indigo-500">
                  {profile.summary.night_cdr_share_pct}%
                </div>
              </div>
            </div>
          </div>

          <div className="grid gap-5 lg:grid-cols-2">
            <RoutineBaseCard
              caseId={caseId}
              title="Probable Night-Stay Tower"
              subtitle="Statistical nighttime routine estimate"
              isNight
              base={profile.night_base}
            />
            <RoutineBaseCard
              caseId={caseId}
              title="Probable Daytime Base Tower"
              subtitle="Statistical working-hour routine estimate"
              isNight={false}
              base={profile.day_base}
            />
          </div>

          <div className="grid gap-5 lg:grid-cols-2">
            <div className={cardClass}>
              <div className="flex items-center gap-2 font-semibold">
                <Smartphone className="h-4 w-4 text-amber-500" />
                <h3>Associated Hardware (IMEIs) &amp; SIM Sharing</h3>
              </div>
              {profile.imeis.length === 0 ? (
                <p className="mt-3 text-sm text-slate-500">No IMEI recorded for this subscriber.</p>
              ) : (
                <div className="mt-3 space-y-2.5">
                  {profile.imeis.map((entry) => (
                    <div key={entry.imei} className={subCardClass}>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono text-sm font-semibold">{entry.imei}</span>
                        {entry.shared_with_subscribers.length > 0 ? (
                          <span className="rounded-full bg-rose-500/15 px-2.5 py-0.5 text-xs font-semibold text-rose-600 dark:text-rose-300">
                            Shared across {entry.shared_with_subscribers.length + 1} numbers
                          </span>
                        ) : (
                          <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-xs font-semibold text-emerald-700 dark:text-emerald-300">
                            Single subscriber observed
                          </span>
                        )}
                      </div>
                      {entry.shared_with_subscribers.length > 0 && (
                        <p className="mt-1.5 font-mono text-xs text-rose-600 dark:text-rose-300">
                          Other numbers on this IMEI: {entry.shared_with_subscribers.join(', ')}
                        </p>
                      )}
                      {entry.source_refs[0] && (
                        <div className="mt-2">
                          <EvidenceRowInspector
                            caseId={caseId}
                            fileId={entry.source_refs[0].file_id}
                            rowNum={entry.source_refs[0].source_row_num}
                          />
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className={cardClass}>
              <div className="flex items-center gap-2 font-semibold">
                <AlertTriangle className="h-4 w-4 text-rose-500" />
                <h3>Correlation &amp; Impossible Travel Alerts ({profile.correlation_alerts.length})</h3>
              </div>
              {profile.correlation_alerts.length === 0 ? (
                <p className="mt-3 text-sm text-slate-500">
                  No persisted correlation findings for this subscriber yet. Run <strong>Correlation Triage</strong> to generate leads (including <code>IMPOSSIBLE_TRAVEL</code>).
                </p>
              ) : (
                <div className="mt-3 max-h-72 space-y-2 overflow-y-auto pr-1">
                  {profile.correlation_alerts.map((alert) => (
                    <div key={alert.finding_id} className={subCardClass}>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span
                          className={`rounded px-2 py-0.5 font-mono text-[11px] font-bold ${
                            alert.rule_code === 'IMPOSSIBLE_TRAVEL'
                              ? 'bg-rose-500/15 text-rose-600 dark:text-rose-300'
                              : 'bg-cyan-500/15 text-cyan-700 dark:text-cyan-300'
                          }`}
                        >
                          {alert.rule_code}
                        </span>
                        <span className="font-mono text-[11px] text-slate-500">
                          {alert.analyst_status}
                          {alert.time_delta_sec !== null ? ` · Δ ${alert.time_delta_sec}s` : ''}
                        </span>
                      </div>
                      <div className="mt-1.5 font-mono text-xs font-semibold">
                        {alert.primary_entity} → {alert.secondary_entity}
                      </div>
                      {alert.rule_description && (
                        <p className="mt-1 text-xs text-slate-500">{alert.rule_description}</p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="grid gap-5 lg:grid-cols-2">
            <div className={cardClass}>
              <div className="mb-3 flex items-center gap-2 font-semibold">
                <Phone className="h-4 w-4 text-blue-500" />
                <h3>Top 5 Contacts</h3>
              </div>
              {profile.top_contacts.length === 0 ? (
                <p className="text-sm text-slate-500">No CDR contacts in range.</p>
              ) : (
                <div className={tableWrapClass}>
                  <table className="w-full text-left text-xs tabular-nums">
                    <thead>
                      <tr className={tableHeadRowClass}>
                        <th className="px-3 py-2">Contact</th>
                        <th className="px-3 py-2">Calls</th>
                        <th className="px-3 py-2">Duration</th>
                        <th className="px-3 py-2">Source</th>
                      </tr>
                    </thead>
                    <tbody>
                      {profile.top_contacts.map((contact) => (
                        <tr key={contact.contact} className={tableBodyRowClass}>
                          <td className="px-3 py-2 font-mono font-semibold">{contact.contact}</td>
                          <td className="px-3 py-2">{contact.call_count}</td>
                          <td className="px-3 py-2">{contact.total_duration_sec}s</td>
                          <td className="px-3 py-2">
                            {contact.source_refs[0] && (
                              <EvidenceRowInspector
                                caseId={caseId}
                                fileId={contact.source_refs[0].file_id}
                                rowNum={contact.source_refs[0].source_row_num}
                              />
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className={cardClass}>
              <div className="mb-3 flex items-center gap-2 font-semibold">
                <Globe className="h-4 w-4 text-emerald-500" />
                <h3>Top 5 IPDR Endpoints</h3>
              </div>
              {profile.top_ipdr_destinations.length === 0 ? (
                <p className="text-sm text-slate-500">No IPDR sessions recorded in range.</p>
              ) : (
                <div className={tableWrapClass}>
                  <table className="w-full text-left text-xs tabular-nums">
                    <thead>
                      <tr className={tableHeadRowClass}>
                        <th className="px-3 py-2">Destination IP</th>
                        <th className="px-3 py-2">Proto / Port</th>
                        <th className="px-3 py-2">Sessions</th>
                        <th className="px-3 py-2">Source</th>
                      </tr>
                    </thead>
                    <tbody>
                      {profile.top_ipdr_destinations.map((dest, idx) => (
                        <tr key={`${dest.dst_ip}-${dest.dst_port ?? 'x'}-${idx}`} className={tableBodyRowClass}>
                          <td className="px-3 py-2 font-mono font-semibold">{dest.dst_ip}</td>
                          <td className="px-3 py-2 font-mono">
                            {dest.protocol}
                            {dest.dst_port !== null ? `:${dest.dst_port}` : ''}
                          </td>
                          <td className="px-3 py-2">{dest.session_count}</td>
                          <td className="px-3 py-2">
                            {dest.source_refs[0] && (
                              <EvidenceRowInspector
                                caseId={caseId}
                                fileId={dest.source_refs[0].file_id}
                                rowNum={dest.source_refs[0].source_row_num}
                              />
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>

          {profile.silent_periods.length > 0 && (
            <div className={cardClass}>
              <div className="mb-3 flex items-center gap-2 font-semibold">
                <Clock className="h-4 w-4 text-amber-500" />
                <h3>Top Silent Blackout Gaps</h3>
              </div>
              <div className="grid gap-2.5 md:grid-cols-2">
                {profile.silent_periods.map((gap, idx) => (
                  <div key={`${gap.start_utc}-${idx}`} className={subCardClass}>
                    <div className="flex items-center justify-between text-xs font-semibold">
                      <span className="font-mono text-amber-600 dark:text-amber-300">
                        {gap.duration_hours}h silence
                      </span>
                      <span className="font-mono text-[11px] text-slate-500">
                        {gap.before_dataset} → {gap.after_dataset}
                      </span>
                    </div>
                    <p className="mt-1 font-mono text-[11px] text-slate-500">
                      {gap.start_utc} → {gap.end_utc}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className={warnBannerClass}>
            <ul className="list-disc space-y-1 pl-4 text-xs">
              {profile.limitations.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        </>
      )}
    </div>
  );
}
