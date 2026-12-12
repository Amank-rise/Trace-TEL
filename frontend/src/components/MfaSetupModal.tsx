import { useEffect, useState, type FormEvent } from 'react';
import { createPortal } from 'react-dom';
import { CheckCircle2, KeyRound, Loader2, ShieldCheck, X } from 'lucide-react';
import { apiClient, errorMessage } from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  infoAlertClass,
  inputClass,
  primaryButton,
} from '../lib/ui';

export function MfaSetupModal({ onClose }: { onClose: () => void }) {
  const [enabled, setEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [secret, setSecret] = useState('');
  const [otpUri, setOtpUri] = useState('');
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function refreshStatus() {
    setLoading(true);
    setError('');
    try {
      const { data } = await apiClient.get<{ enabled: boolean }>('/auth/mfa/status');
      setEnabled(data.enabled);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refreshStatus();
  }, []);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  async function beginSetup() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { data } = await apiClient.post<{ secret: string; otpauth_uri: string }>(
        '/auth/mfa/setup',
      );
      setSecret(data.secret);
      setOtpUri(data.otpauth_uri);
      setCode('');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function verifyAndEnable(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      const { data } = await apiClient.post<{ enabled: boolean }>('/auth/mfa/verify', {
        code: code.trim(),
      });
      setEnabled(data.enabled);
      setSecret('');
      setOtpUri('');
      setCode('');
      setNotice('2-Step Authenticator protection is now active for your account.');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function disableMfa(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      const { data } = await apiClient.post<{ enabled: boolean }>('/auth/mfa/disable', {
        code: code.trim(),
      });
      setEnabled(data.enabled);
      setCode('');
      setNotice('2-Step Authenticator protection was disabled.');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="2-Step Verification (TOTP 2FA)"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className={`${cardClass} tt-enter w-full max-w-md space-y-4`}>
        <div className="flex items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-800">
          <div className="flex items-center gap-2 font-semibold">
            <ShieldCheck className="h-4 w-4 text-cyan-500" />
            <span>2-Step Verification (TOTP 2FA)</span>
          </div>
          <button
            type="button"
            className={compactSecondaryButton}
            onClick={onClose}
            aria-label="Close 2FA settings"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>

        {error && <div role="alert" className={dangerAlertClass}>{error}</div>}
        {notice && <div className={infoAlertClass}>{notice}</div>}

        {loading ? (
          <p className="text-xs text-slate-500">Checking MFA status…</p>
        ) : enabled ? (
          <form onSubmit={disableMfa} className="space-y-3">
            <div className="flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
              <CheckCircle2 className="h-4 w-4 shrink-0" />
              <span>2FA is active. Logins require your 6-digit authenticator code.</span>
            </div>
            <label className="block text-xs font-medium text-slate-600 dark:text-slate-300">
              Enter current 6-digit code to disable 2FA
              <input
                className={`${inputClass} mt-1 font-mono tracking-widest`}
                inputMode="numeric"
                maxLength={6}
                placeholder="123456"
                required
                value={code}
                onChange={(e) => setCode(e.target.value)}
              />
            </label>
            <button className={compactSecondaryButton} disabled={busy}>
              {busy ? 'Disabling…' : 'Disable 2FA'}
            </button>
          </form>
        ) : secret ? (
          <form onSubmit={verifyAndEnable} className="space-y-3">
            <p className="text-xs text-slate-600 dark:text-slate-300">
              Add this secret key manually in any offline authenticator app (Aegis, FreeOTP, Google Authenticator):
            </p>
            <div className="rounded-lg border border-cyan-500/30 bg-slate-950/80 p-3 font-mono text-xs text-cyan-300 break-all">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">Secret Key</div>
              <div className="mt-1 select-all font-bold">{secret}</div>
              <div className="mt-2 text-[10px] uppercase tracking-wider text-slate-400">Provisioning URI</div>
              <div className="mt-1 select-all text-[11px] text-slate-400">{otpUri}</div>
            </div>
            <label className="block text-xs font-medium text-slate-600 dark:text-slate-300">
              Enter the 6-digit code shown in your app
              <input
                className={`${inputClass} mt-1 font-mono tracking-widest`}
                inputMode="numeric"
                maxLength={6}
                placeholder="123456"
                required
                value={code}
                onChange={(e) => setCode(e.target.value)}
              />
            </label>
            <button className={`${primaryButton} w-full`} disabled={busy}>
              {busy && <Loader2 className="h-4 w-4 animate-spin" />}
              Verify &amp; Activate 2FA
            </button>
          </form>
        ) : (
          <div className="space-y-3">
            <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-300">
              Protect your investigator login with offline 6-digit TOTP codes (stored encrypted with AES-256-GCM; works 100% air-gapped).
            </p>
            <button type="button" className={`${primaryButton} w-full`} onClick={beginSetup} disabled={busy}>
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <KeyRound className="h-4 w-4" />}
              Set up 2-Step Verification
            </button>
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}
