import { useEffect, useMemo, useState } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  Fingerprint,
  Loader2,
  RefreshCw,
  Search,
  Smartphone,
} from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type ImeiTrackerResult,
} from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  inputClass,
  subCardClass,
  warnBannerClass,
} from '../lib/ui';
import { EvidenceRowInspector } from './EvidenceRowInspector';

type FindingFilter =
  | 'ALL'
  | 'IMEI_SHARED_ACROSS_NUMBERS'
  | 'NUMBER_USES_MULTIPLE_IMEIS';

const PAGE_SIZE = 24;

function formatUtcTimestamp(iso: string | null): string {
  if (!iso) return 'Unavailable';
  return iso.replace('T', ' ').replace(/\+00:00$|Z$/, ' UTC');
}

export function ImeiTrackerPanel({ caseId }: { caseId: string }) {
  const [result, setResult] = useState<ImeiTrackerResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [findingFilter, setFindingFilter] = useState<FindingFilter>('ALL');
  const [page, setPage] = useState(1);

  async function load() {
    setLoading(true);
    setError('');
    try {
      const { data } = await apiClient.get<ImeiTrackerResult>(
        `/cases/${caseId}/analytics/imei-tracker`,
      );
      setResult(data);
      setPage(1);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, [caseId]);

  const counts = useMemo(() => {
    const links = result?.links ?? [];
    let sharedImei = 0;
    let multiImei = 0;
    for (const link of links) {
      if (link.finding_types.includes('IMEI_SHARED_ACROSS_NUMBERS')) sharedImei += 1;
      if (link.finding_types.includes('NUMBER_USES_MULTIPLE_IMEIS')) multiImei += 1;
    }
    return { total: links.length, sharedImei, multiImei };
  }, [result]);

  const filteredLinks = useMemo(() => {
    const links = result?.links ?? [];
    const needle = query.trim().toLowerCase();
    return links.filter((link) => {
      if (findingFilter !== 'ALL' && !link.finding_types.includes(findingFilter)) {
        return false;
      }
      if (!needle) return true;
      return (
        link.imei.toLowerCase().includes(needle) ||
        link.subscriber_id.toLowerCase().includes(needle) ||
        link.linked_subscribers.some((s) => s.toLowerCase().includes(needle)) ||
        link.linked_imeis.some((i) => i.toLowerCase().includes(needle))
      );
    });
  }, [result, query, findingFilter]);

  const totalPages = Math.max(1, Math.ceil(filteredLinks.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const visibleLinks = useMemo(() => {
    const start = (safePage - 1) * PAGE_SIZE;
    return filteredLinks.slice(start, start + PAGE_SIZE);
  }, [filteredLinks, safePage]);

  return (
    <section className="tt-enter space-y-4">
      <div className={warnBannerClass}>
        Associations are derived from normalized CDR calling-party and tower records. A shared IMEI or changing association is an investigative lead, not proof of identity.
      </div>

      <div className={`${cardClass} space-y-3`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="font-semibold">Shadow / IMEI Tracker</h2>
            <p className="mt-1 text-xs text-slate-500">
              Case-scoped SIM/device association changes with source-row drill-down.
            </p>
          </div>
          <button
            type="button"
            className={compactSecondaryButton}
            disabled={loading}
            onClick={() => void load()}
          >
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            Refresh
          </button>
        </div>

        {result && result.links.length > 0 && (
          <div className="grid gap-3 border-t border-slate-200/70 pt-3 dark:border-slate-800 md:grid-cols-[1fr_auto] md:items-center">
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-400" />
              <input
                id="imei-tracker-search"
                name="imei_tracker_search"
                className={`${inputClass} pl-8 font-mono text-xs`}
                placeholder="Filter by IMEI or phone number (+91…)…"
                aria-label="Filter Shadow / IMEI tracker by IMEI or phone number"
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setPage(1);
                }}
              />
            </div>
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              {(
                [
                  ['ALL', `All (${counts.total})`],
                  ['IMEI_SHARED_ACROSS_NUMBERS', `Shared IMEI (${counts.sharedImei})`],
                  ['NUMBER_USES_MULTIPLE_IMEIS', `Multi-IMEI Number (${counts.multiImei})`],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => {
                    setFindingFilter(key);
                    setPage(1);
                  }}
                  className={
                    findingFilter === key
                      ? 'whitespace-nowrap rounded-md bg-cyan-600 px-2.5 py-1.5 font-semibold text-white'
                      : `${compactSecondaryButton} whitespace-nowrap`
                  }
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}

      {loading && !result ? (
        <p role="status" className="px-2 py-4 text-sm text-slate-500">Loading case associations…</p>
      ) : filteredLinks.length > 0 ? (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-500">
            <span className="tabular-nums">
              Showing {(safePage - 1) * PAGE_SIZE + 1}–
              {Math.min(safePage * PAGE_SIZE, filteredLinks.length)} of {filteredLinks.length} matching links
            </span>
            {totalPages > 1 && (
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  className={compactSecondaryButton}
                  disabled={safePage <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                >
                  <ChevronLeft className="h-3.5 w-3.5" /> Prev
                </button>
                <span className="px-2 font-mono tabular-nums">
                  Page {safePage} / {totalPages}
                </span>
                <button
                  type="button"
                  className={compactSecondaryButton}
                  disabled={safePage >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                >
                  Next <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            )}
          </div>

          <div className="grid items-start gap-3 xl:grid-cols-2">
            {visibleLinks.map((link) => {
              const otherSubscribers = link.linked_subscribers.filter(
                (sub) => sub !== link.subscriber_id,
              );
              const otherImeis = link.linked_imeis.filter(
                (imei) => imei !== link.imei,
              );
              return (
                <article key={`${link.subscriber_id}-${link.imei}`} className={`${subCardClass} space-y-3`}>
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <Fingerprint className="h-4 w-4 shrink-0 text-cyan-500" />
                        <span className="break-all font-mono text-sm font-semibold">{link.imei}</span>
                      </div>
                      <div className="mt-1 flex items-center gap-2 text-xs text-slate-500">
                        <Smartphone className="h-3.5 w-3.5 shrink-0" />
                        <span className="break-all font-mono">{link.subscriber_id}</span>
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {link.finding_types.map((finding) => (
                        <span
                          key={finding}
                          className="whitespace-nowrap rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 font-mono text-[10px] text-amber-700 dark:text-amber-300"
                        >
                          {finding.replaceAll('_', ' ')}
                        </span>
                      ))}
                    </div>
                  </div>

                  <div className="grid gap-1.5 text-xs">
                    <p>
                      <span className="text-slate-500">Other numbers on this IMEI: </span>
                      <span className="font-mono">
                        {otherSubscribers.length > 0 ? otherSubscribers.join(', ') : 'None (single number)'}
                      </span>
                    </p>
                    <p>
                      <span className="text-slate-500">Other IMEIs used by number: </span>
                      <span className="font-mono">
                        {otherImeis.length > 0 ? otherImeis.join(', ') : 'None (single device)'}
                      </span>
                    </p>
                    <div className="flex flex-wrap gap-x-4 gap-y-1 pt-0.5 tabular-nums text-slate-600 dark:text-slate-300">
                      <span>CDR records: <strong>{link.cdr_count}</strong></span>
                      <span>Tower hits: <strong>{link.tower_hit_count}</strong></span>
                      <span className="whitespace-nowrap">
                        First: <span className="font-mono">{formatUtcTimestamp(link.first_seen_utc)}</span>
                      </span>
                      <span className="whitespace-nowrap">
                        Last: <span className="font-mono">{formatUtcTimestamp(link.last_seen_utc)}</span>
                      </span>
                    </div>
                  </div>

                  <details className="border-t border-slate-200/70 pt-2 dark:border-slate-700">
                    <summary className="cursor-pointer text-xs font-medium text-cyan-700 dark:text-cyan-300">
                      Source files and rows ({link.source_ref_count})
                    </summary>
                    <ul className="mt-2 max-h-80 space-y-2 overflow-auto text-xs">
                      {link.source_refs.slice(0, 20).map((source, index) => (
                        <li
                          key={`${source.file_id}-${source.source_row_num}-${index}`}
                          className="rounded-md bg-slate-100/70 p-2 dark:bg-slate-900/70"
                        >
                          <p className="mb-1 break-all">
                            {source.original_filename || source.file_id} · {source.dataset_type} ·{' '}
                            <span className="font-mono">{formatUtcTimestamp(source.timestamp_utc)}</span>
                          </p>
                          <EvidenceRowInspector
                            caseId={caseId}
                            fileId={source.file_id}
                            rowNum={source.source_row_num}
                          />
                        </li>
                      ))}
                      {link.source_ref_count > 20 && (
                        <li className="text-slate-500">Showing the first 20 source rows.</li>
                      )}
                    </ul>
                  </details>
                </article>
              );
            })}
          </div>
        </>
      ) : !loading && result ? (
        <div className={cardClass}>
          <p className="text-sm text-slate-500">
            {result.links.length === 0
              ? 'No multi-number or multi-device associations were found in this case.'
              : 'No associations match your current search or filter.'}
          </p>
        </div>
      ) : null}

      {result && (
        <ul className="list-disc space-y-1 pl-5 text-xs text-slate-500">
          {result.limitations.map((item) => <li key={item}>{item}</li>)}
        </ul>
      )}
    </section>
  );
}
