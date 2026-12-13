import { useEffect, useState, type FormEvent } from 'react';
import { GitCompareArrows, Loader2, RadioTower, Smartphone, Users } from 'lucide-react';
import { apiClient, errorMessage, type CompareSubscribersResult, type TopEntitiesResult } from '../lib/api';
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

export function CompareSubscribersPanel({ caseId }: { caseId: string }) {
  const [input, setInput] = useState('');
  const [suggestions, setSuggestions] = useState<TopEntitiesResult>({ subscribers: [], cells: [] });
  const [result, setResult] = useState<CompareSubscribersResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    apiClient.get<TopEntitiesResult>(`/cases/${caseId}/analytics/top-entities`)
      .then(({ data }) => setSuggestions(data))
      .catch((requestError: unknown) => setError(errorMessage(requestError)));
  }, [caseId]);

  async function runCompare(event: FormEvent) {
    event.preventDefault();
    setLoading(true);
    setError('');
    try {
      const { data } = await apiClient.get<CompareSubscribersResult>(
        `/cases/${caseId}/analytics/compare`,
        { params: { subscribers: input } },
      );
      setResult(data);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="tt-enter space-y-5">
      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}

      <form onSubmit={runCompare} className={`${cardClass} flex flex-wrap items-end gap-3`}>
        <label className="min-w-[280px] flex-1 text-xs font-medium text-slate-600 dark:text-slate-300">
          Subscribers to compare (2–5 comma-separated numbers)
          <input
            className={`${inputClass} mt-1 font-mono`}
            required
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Subscriber IDs separated by commas"
          />
        </label>
        <button className={primaryButton} disabled={loading}>
          {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <GitCompareArrows className="h-4 w-4" />}
          {loading ? 'Comparing…' : 'Compare subscribers'}
        </button>
        <button
          type="button"
          className={secondaryButton}
          onClick={() => setInput(suggestions.subscribers.slice(0, 5).join(', '))}
          disabled={suggestions.subscribers.length < 2}
        >
          Use top case subscribers
        </button>
      </form>

      {result && (
        <>
          <div className={cardClass}>
            <h3 className="mb-3 font-semibold">Activity overview per subscriber</h3>
            <div className={tableWrapClass}>
              <table className="w-full text-left text-sm tabular-nums">
                <thead>
                  <tr className={tableHeadRowClass}>
                    <th className="px-3 py-2.5">Subscriber</th>
                    <th className="px-3 py-2.5">CDRs</th>
                    <th className="px-3 py-2.5">IPDRs</th>
                    <th className="px-3 py-2.5">Tower hits</th>
                    <th className="px-3 py-2.5">Contacts</th>
                    <th className="px-3 py-2.5">Cells</th>
                    <th className="px-3 py-2.5">IMEIs</th>
                  </tr>
                </thead>
                <tbody>
                  {result.per_subscriber.map((row) => (
                    <tr key={row.subscriber_id} className={tableBodyRowClass}>
                      <td className="px-3 py-2.5 font-mono font-semibold">{row.subscriber_id}</td>
                      <td className="px-3 py-2.5">{row.cdr_count}</td>
                      <td className="px-3 py-2.5">{row.ipdr_count}</td>
                      <td className="px-3 py-2.5">{row.tower_count}</td>
                      <td className="px-3 py-2.5">{row.unique_contacts}</td>
                      <td className="px-3 py-2.5">{row.unique_cells}</td>
                      <td className="px-3 py-2.5 font-mono text-xs">{row.imeis.join(', ') || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="grid gap-5 lg:grid-cols-3">
            <div className={cardClass}>
              <div className="flex items-center gap-2 font-semibold">
                <Smartphone className="h-4 w-4 text-rose-500" />
                <h3>Shared IMEIs ({result.shared_imeis.length})</h3>
              </div>
              {result.shared_imeis.length === 0 ? (
                <p className="mt-2 text-xs text-slate-500">No shared IMEIs observed.</p>
              ) : (
                <ul className="mt-3 space-y-2 text-xs">
                  {result.shared_imeis.map((item) => (
                    <li key={item.imei} className="rounded-xl border border-rose-300/80 bg-rose-50/70 p-2.5 dark:border-rose-900 dark:bg-rose-950/40">
                      <div className="font-mono font-semibold">{item.imei}</div>
                      <div className="mt-1 tabular-nums text-slate-600 dark:text-slate-300">
                        {Object.entries(item.subscriber_counts).map(([sub, cnt]) => `${sub}: ${cnt}`).join(' · ')}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className={cardClass}>
              <div className="flex items-center gap-2 font-semibold">
                <Users className="h-4 w-4 text-sky-500" />
                <h3>Common contacts ({result.shared_contacts.length})</h3>
              </div>
              {result.shared_contacts.length === 0 ? (
                <p className="mt-2 text-xs text-slate-500">No common contacts found.</p>
              ) : (
                <ul className="mt-3 max-h-64 space-y-2 overflow-auto text-xs">
                  {result.shared_contacts.map((item) => (
                    <li key={item.contact} className="rounded-xl border border-slate-200/80 p-2.5 dark:border-slate-800">
                      <div className="font-mono font-semibold">{item.contact}</div>
                      <div className="mt-1 tabular-nums text-slate-500">
                        {Object.entries(item.subscriber_counts).map(([sub, cnt]) => `${sub}: ${cnt}`).join(' · ')}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className={cardClass}>
              <div className="flex items-center gap-2 font-semibold">
                <RadioTower className="h-4 w-4 text-violet-500" />
                <h3>Shared towers ({result.shared_cells.length})</h3>
              </div>
              {result.shared_cells.length === 0 ? (
                <p className="mt-2 text-xs text-slate-500">No shared cell towers found.</p>
              ) : (
                <ul className="mt-3 max-h-64 space-y-2 overflow-auto text-xs">
                  {result.shared_cells.map((item) => (
                    <li key={item.cell_id} className="rounded-xl border border-slate-200/80 p-2.5 dark:border-slate-800">
                      <div className="flex justify-between font-mono font-semibold">
                        <span>{item.cell_id}</span>
                        {item.min_time_delta_sec !== null && (
                          <span className="tabular-nums text-sky-600 dark:text-sky-400">min Δ {item.min_time_delta_sec}s</span>
                        )}
                      </div>
                      <div className="mt-1 tabular-nums text-slate-500">
                        {Object.entries(item.subscriber_counts).map(([sub, cnt]) => `${sub}: ${cnt}`).join(' · ')}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <ul className="list-disc space-y-1 pl-5 text-xs text-slate-500">
            {result.limitations.map((item) => <li key={item}>{item}</li>)}
          </ul>
        </>
      )}
    </div>
  );
}
