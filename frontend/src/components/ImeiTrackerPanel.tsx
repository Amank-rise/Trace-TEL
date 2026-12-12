import { useEffect, useState } from 'react';
import { Fingerprint, Loader2, RefreshCw, Smartphone } from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type ImeiTrackerResult,
} from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  subCardClass,
  warnBannerClass,
} from '../lib/ui';
import { EvidenceRowInspector } from './EvidenceRowInspector';

export function ImeiTrackerPanel({ caseId }: { caseId: string }) {
  const [result, setResult] = useState<ImeiTrackerResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  async function load() {
    setLoading(true);
    setError('');
    try {
      const { data } = await apiClient.get<ImeiTrackerResult>(
        `/cases/${caseId}/analytics/imei-tracker`,
      );
      setResult(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, [caseId]);

  return (
    <section className="tt-enter space-y-4">
      <div className={warnBannerClass}>
        Associations are derived from normalized CDR calling-party and tower records. A shared IMEI or changing association is an investigative lead, not proof of identity.
      </div>
      <div className={`${cardClass} flex flex-wrap items-center justify-between gap-3`}>
        <div>
          <h2 className="font-semibold">Shadow / IMEI Tracker</h2>
          <p className="mt-1 text-xs text-slate-500">Case-scoped SIM/device association changes with source-row drill-down.</p>
        </div>
        <button type="button" className={compactSecondaryButton} disabled={loading} onClick={() => void load()}>
          {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          Refresh
        </button>
      </div>
      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}
      {loading && !result ? (
        <p role="status" className="px-2 py-4 text-sm text-slate-500">Loading case associations…</p>
      ) : result?.links.length ? (
        <div className="grid gap-3 xl:grid-cols-2">
          {result.links.map((link) => (
            <article key={`${link.subscriber_id}-${link.imei}`} className={`${subCardClass} space-y-3`}>
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <Fingerprint className="h-4 w-4 text-cyan-500" />
                    <span className="font-mono text-sm font-semibold">{link.imei}</span>
                  </div>
                  <div className="mt-1 flex items-center gap-2 text-xs text-slate-500">
                    <Smartphone className="h-3.5 w-3.5" />
                    <span className="font-mono">{link.subscriber_id}</span>
                  </div>
                </div>
                <div className="flex flex-wrap gap-1">
                  {link.finding_types.map((finding) => (
                    <span key={finding} className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 font-mono text-[10px] text-amber-700 dark:text-amber-300">
                      {finding.replaceAll('_', ' ')}
                    </span>
                  ))}
                </div>
              </div>
              <div className="grid gap-2 text-xs sm:grid-cols-2">
                <p>Linked numbers: <span className="font-mono">{link.linked_subscribers.join(', ')}</span></p>
                <p>Other IMEIs for number: <span className="font-mono">{link.linked_imeis.join(', ')}</span></p>
                <p>CDR records: {link.cdr_count} · Tower hits: {link.tower_hit_count}</p>
                <p>First / last seen (UTC): {link.first_seen_utc || '—'} / {link.last_seen_utc || '—'}</p>
              </div>
              <details className="border-t border-slate-200/70 pt-2 dark:border-slate-700">
                <summary className="cursor-pointer text-xs font-medium text-cyan-700 dark:text-cyan-300">
                  Source files and rows ({link.source_ref_count})
                </summary>
                <ul className="mt-2 max-h-80 space-y-2 overflow-auto text-xs">
                  {link.source_refs.slice(0, 20).map((source, index) => (
                    <li key={`${source.file_id}-${source.source_row_num}-${index}`} className="rounded-md bg-slate-100/70 p-2 dark:bg-slate-900/70">
                      <p className="mb-1 break-all">{source.original_filename || source.file_id} · {source.dataset_type} · {source.timestamp_utc || 'time unavailable'}</p>
                      <EvidenceRowInspector caseId={caseId} fileId={source.file_id} rowNum={source.source_row_num} />
                    </li>
                  ))}
                  {link.source_ref_count > 20 && <li className="text-slate-500">Showing the first 20 source rows.</li>}
                </ul>
              </details>
            </article>
          ))}
        </div>
      ) : !loading && result ? (
        <div className={cardClass}><p className="text-sm text-slate-500">No multi-number or multi-device associations were found in this case.</p></div>
      ) : null}
      {result && (
        <ul className="list-disc space-y-1 pl-5 text-xs text-slate-500">
          {result.limitations.map((item) => <li key={item}>{item}</li>)}
        </ul>
      )}
    </section>
  );
}
