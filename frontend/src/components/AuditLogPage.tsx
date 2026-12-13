import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, Download, Loader2, ShieldAlert, ShieldCheck } from 'lucide-react';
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
  const [reportFile, setReportFile] = useState<File | null>(null);
  const [signatureFile, setSignatureFile] = useState<File | null>(null);
  const [reportVerification, setReportVerification] = useState<{
    verified: boolean;
    algorithm: string;
    key_fingerprint_sha256: string | null;
    report_sha256: string;
  } | null>(null);
  const [signedCheckpoint, setSignedCheckpoint] = useState<{
    checkpoint: { seq_id: number; entry_hash: string; verified_entries: number };
    signature: {
      algorithm: string;
      key_fingerprint_sha256: string;
      public_key_pem_base64: string;
      payload_sha256: string;
      signature_base64: string;
    };
    trusted_key_fingerprint_sha256: string;
  } | null>(null);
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

  async function verifyReportSignature() {
    if (!reportFile || !signatureFile) return;
    setVerifying(true);
    setError('');
    setReportVerification(null);
    try {
      const form = new FormData();
      form.append('report_file', reportFile);
      form.append('signature_file', signatureFile);
      const { data } = await apiClient.post('/audit/verify-report', form);
      setReportVerification(data);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setVerifying(false);
    }
  }

  async function createSignedCheckpoint() {
    setVerifying(true);
    setError('');
    setSignedCheckpoint(null);
    try {
      const { data } = await apiClient.post('/audit/signed-checkpoint');
      setSignedCheckpoint(data);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setVerifying(false);
    }
  }

  function downloadSignedCheckpoint() {
    if (!signedCheckpoint) return;
    const objectUrl = URL.createObjectURL(
      new Blob([JSON.stringify(signedCheckpoint, null, 2)], { type: 'application/json' }),
    );
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = `audit-checkpoint-${signedCheckpoint.checkpoint.seq_id}.sig.json`;
    anchor.click();
    URL.revokeObjectURL(objectUrl);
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
        <div className="flex flex-wrap gap-2">
          <button className={primaryButton} onClick={() => void verifyChain()} disabled={verifying}>
            {verifying ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}
            {verifying ? 'Verifying chain…' : 'Verify SHA-256 chain'}
          </button>
          <button className={compactSecondaryButton} onClick={() => void createSignedCheckpoint()} disabled={verifying}>
            <ShieldCheck className="h-4 w-4" /> Create signed checkpoint
          </button>
        </div>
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
      {signedCheckpoint && (
        <div className="rounded-xl border border-emerald-300 bg-emerald-50 px-4 py-3 text-xs text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200">
          <p className="font-semibold">Ed25519 checkpoint signed · {signedCheckpoint.checkpoint.verified_entries} audit entries</p>
          <p className="mt-1 break-all">Head: seq {signedCheckpoint.checkpoint.seq_id} · {signedCheckpoint.checkpoint.entry_hash}</p>
          <p className="break-all">Key fingerprint: {signedCheckpoint.signature.key_fingerprint_sha256}</p>
          <button className={`${compactSecondaryButton} mt-2`} onClick={downloadSignedCheckpoint}>
            <Download className="h-3.5 w-3.5" /> Download signed checkpoint
          </button>
        </div>
      )}

      <div className={`${cardClass} space-y-3`}>
        <div>
          <h2 className="font-semibold">Verify a signed report</h2>
          <p className="text-xs text-slate-500">Choose a TRACE-TEL PDF/XLSX and its downloaded .sig.json sidecar.</p>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-1 text-xs">
            <span className="block font-medium">Report file</span>
            <input type="file" accept=".pdf,.xlsx" onChange={(event) => setReportFile(event.target.files?.[0] ?? null)} />
          </label>
          <label className="space-y-1 text-xs">
            <span className="block font-medium">Detached signature</span>
            <input type="file" accept=".json" onChange={(event) => setSignatureFile(event.target.files?.[0] ?? null)} />
          </label>
        </div>
        <button className={compactSecondaryButton} disabled={!reportFile || !signatureFile || verifying} onClick={() => void verifyReportSignature()}>
          <ShieldCheck className="h-3.5 w-3.5" /> Verify Ed25519 signature
        </button>
        {reportVerification && (
          <div className={`rounded-lg border p-3 text-xs ${reportVerification.verified ? 'border-emerald-300 bg-emerald-50 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200' : dangerAlertClass}`}>
            <p className="font-semibold">{reportVerification.verified ? 'Signature valid' : 'Signature invalid or report altered'}</p>
            <p className="mt-1 break-all">Fingerprint: {reportVerification.key_fingerprint_sha256 || 'Unavailable'}</p>
            <p className="break-all">SHA-256: {reportVerification.report_sha256}</p>
          </div>
        )}
      </div>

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
