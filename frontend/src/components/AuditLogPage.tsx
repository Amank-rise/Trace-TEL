import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, Loader2, ShieldAlert, ShieldCheck } from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type AuditLogEntry,
  type AuditVerifyResult,
} from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  primaryButton,
  shellClass,
  tableBodyRowClass,
  tableHeadRowClass,
  tableWrapClass,
} from '../lib/ui';

export function AuditLogPage() {
  const [logs, setLogs] = useState<AuditLogEntry[]>([]);
  const [page, setPage] = useState(1);
  const [verify, setVerify] = useState<AuditVerifyResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [verifying, setVerifying] = useState(false);
  const [error, setError] = useState('');

  async function load(targetPage: number) {
    setLoading(true);
    setError('');
    try {
      const { data } = await apiClient.get<AuditLogEntry[]>('/audit/logs', {
        params: { page: targetPage, page_size: 50 },
      });
      setLogs(data);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load(page);
  }, [page]);

  async function verifyChain() {
    setVerifying(true);
    setError('');
    try {
      const { data } = await apiClient.get<AuditVerifyResult>('/audit/verify');
      setVerify(data);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setVerifying(false);
    }
  }

  return (
    <section className={`${shellClass} tt-enter space-y-5`}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link className="inline-flex items-center gap-1 text-sm text-sky-600 hover:underline dark:text-sky-400" to="/cases">
            <ArrowLeft className="h-3.5 w-3.5" /> All cases
          </Link>
          <h1 className="mt-1 text-2xl font-bold tracking-tight">Tamper-Evident Audit Log</h1>
          <p className="text-sm text-slate-500">
            SHA-256 hash-chained append-only record of logins, uploads, queries, finding reviews, and exports.
          </p>
        </div>
        <button className={primaryButton} onClick={() => void verifyChain()} disabled={verifying}>
          {verifying ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}
          {verifying ? 'Verifying chain…' : 'Verify SHA-256 chain'}
        </button>
      </div>

      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}

      {verify && (
        <div
          className={`flex items-center gap-2 rounded-xl border px-4 py-3 text-sm ${
            verify.chain_intact
              ? 'border-emerald-300 bg-emerald-50 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200'
              : 'border-red-300 bg-red-50 text-red-900 dark:border-red-800 dark:bg-red-950 dark:text-red-200'
          }`}
        >
          {verify.chain_intact ? <ShieldCheck className="h-4 w-4 shrink-0" /> : <ShieldAlert className="h-4 w-4 shrink-0" />}
          <div>
            {verify.chain_intact ? (
              <strong>Hash chain intact:</strong>
            ) : (
              <strong>Chain tamper detected at seq_id {verify.broken_at_seq_id}:</strong>
            )}{' '}
            verified {verify.total_entries} audit entries.
          </div>
        </div>
      )}

      <div className={cardClass}>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-semibold">Recent audit entries (page {page})</h2>
          <div className="flex gap-2">
            <button
              className={compactSecondaryButton}
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              Previous
            </button>
            <button
              className={compactSecondaryButton}
              disabled={logs.length < 50}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </button>
          </div>
        </div>

        {loading ? (
          <p className="text-sm text-slate-500">Loading audit logs…</p>
        ) : (
          <div className={tableWrapClass}>
            <table className="w-full min-w-[900px] text-left text-xs tabular-nums">
              <thead>
                <tr className={tableHeadRowClass}>
                  <th className="px-3 py-2.5">Seq</th>
                  <th className="px-3 py-2.5">Time (UTC)</th>
                  <th className="px-3 py-2.5">Actor</th>
                  <th className="px-3 py-2.5">Action</th>
                  <th className="px-3 py-2.5">Outcome</th>
                  <th className="px-3 py-2.5">Target</th>
                  <th className="px-3 py-2.5">Entry hash</th>
                </tr>
              </thead>
              <tbody>
                {logs.map((entry) => (
                  <tr key={entry.seq_id} className={tableBodyRowClass}>
                    <td className="px-3 py-2.5 font-mono">{entry.seq_id}</td>
                    <td className="px-3 py-2.5">{new Date(entry.event_time_utc).toLocaleString()}</td>
                    <td className="px-3 py-2.5">
                      {entry.actor_username || '—'} {entry.actor_role ? `(${entry.actor_role})` : ''}
                    </td>
                    <td className="px-3 py-2.5 font-semibold">{entry.action_type}</td>
                    <td className="px-3 py-2.5">
                      <span className="rounded-full bg-emerald-500/10 px-2 py-0.5 font-medium text-emerald-700 dark:text-emerald-300">
                        {entry.outcome || '—'}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 font-mono">{entry.target_resource || '—'}</td>
                    <td className="px-3 py-2.5 font-mono text-slate-500">{entry.entry_hash.slice(0, 16)}…</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
