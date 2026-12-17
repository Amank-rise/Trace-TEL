import { useEffect, useMemo, useState, type DragEvent, type FormEvent, type ReactNode } from 'react';
import {
  Link,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useParams,
  useSearchParams,
} from 'react-router-dom';
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  BarChart3,
  BookmarkCheck,
  CheckCircle2,
  Clock,
  Database,
  Download,
  Eye,
  EyeOff,
  FileCheck2,
  FileSpreadsheet,
  FolderKanban,
  FolderPlus,
  GitCompare,
  GitCompareArrows,
  Globe,
  Loader2,
  Lock,
  LogOut,
  MapPin,
  Menu,
  Moon,
  Network,
  Phone,
  Radio,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Smartphone,
  Sun,
  UploadCloud,
  UserCheck,
  X,
} from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type AnalyticsSummary,
  type CaseRecord,
  type CellSitePage,
  type ColumnMapping,
  type CorrelationFinding,
  type DemoGenerateResult,
  type EvidenceFile,
  type EntitySuggestion,
  type EntitySuggestionResult,
  type FindingsPage,
  type MappingPreview,
  type ParserTemplate,
  type QualityReport,
  type ReportRecord,
  type ReportSignatureVerification,
  type TimelineResult,
  type TopEntitiesResult,
  type TopContactsResult,
  type TopIPDRDestinationsResult,
  type TowerObservationsResult,
  type UserProfile,
} from './lib/api';
import { EvidenceRowInspector } from './components/EvidenceRowInspector';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  heroCardClass,
  infoAlertClass,
  inputClass,
  primaryButton,
  secondaryButton,
  shellClass,
  subCardClass,
  tableBodyRowClass,
  tableHeadRowClass,
  tableWrapClass,
} from './lib/ui';
import { AnalyticsCharts } from './components/AnalyticsCharts';
import { AuditLogPage } from './components/AuditLogPage';
import { CaseNotesPanel } from './components/CaseNotesPanel';
import { CellSiteMapPanel } from './components/CellSiteMapPanel';
import { CompareSubscribersPanel } from './components/CompareSubscribersPanel';
import { MfaSetupModal } from './components/MfaSetupModal';
import { NetworkGraphPanel } from './components/NetworkGraphPanel';
import { QualityReportModal } from './components/QualityReportModal';
import { RawFileViewerModal } from './components/RawFileViewerModal';
import { SuspectProfilePanel } from './components/SuspectProfilePanel';
import { ImeiTrackerPanel } from './components/ImeiTrackerPanel';
import { buildTimeRangeParams, TimeRangeInputs } from './components/TimeRangeInputs';
import { TowerCommonDumpsPanel } from './components/TowerCommonDumpsPanel';

type CaseTab = 'evidence' | 'analytics' | 'findings' | 'notes' | 'reports';
type AnalyticsView =
  | 'summary'
  | 'suspect'
  | 'charts'
  | 'graph'
  | 'map'
  | 'compare'
  | 'imei'
  | 'timeline'
  | 'cdr'
  | 'ipdr'
  | 'tower';

const FINDING_BADGE: Record<string, string> = {
  RELEVANT: 'bg-emerald-500/15 text-emerald-700 border-emerald-500/35 dark:text-emerald-300',
  REQUIRES_VERIFICATION: 'bg-indigo-500/15 text-indigo-700 border-indigo-500/35 dark:text-indigo-300',
  NOT_RELEVANT: 'bg-slate-500/15 text-slate-600 border-slate-500/35 dark:text-slate-400',
  UNVERIFIED: 'bg-amber-500/15 text-amber-800 border-amber-500/35 dark:text-amber-200',
};

const DATASET_BADGE: Record<string, string> = {
  CDR: 'bg-cyan-500/15 text-cyan-700 dark:text-cyan-300',
  IPDR: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
  TOWER: 'bg-violet-500/15 text-violet-700 dark:text-violet-300',
  CELL_SITE: 'bg-amber-500/15 text-amber-700 dark:text-amber-300',
};

function Message({ children, kind = 'error' }: { children: ReactNode; kind?: 'error' | 'info' }) {
  return (
    <div role={kind === 'error' ? 'alert' : 'status'} className={kind === 'error' ? dangerAlertClass : infoAlertClass}>
      {children}
    </div>
  );
}

function exportCsv(filename: string, headers: string[], rows: unknown[][]) {
  const cell = (value: unknown) => {
    let text = value == null
      ? ''
      : typeof value === 'string'
        ? value
        : JSON.stringify(value);
    if (/^[=+\-@]/.test(text)) text = `'${text}`;
    return `"${text.replaceAll('"', '""')}"`;
  };
  const content = [headers, ...rows]
    .map((row) => row.map(cell).join(','))
    .join('\r\n');
  const objectUrl = URL.createObjectURL(
    new Blob([`\uFEFF${content}`], { type: 'text/csv;charset=utf-8' }),
  );
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function LoginPage({ onLogin }: { onLogin: (profile: UserProfile) => void }) {
  const navigate = useNavigate();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [totpCode, setTotpCode] = useState('');
  const [mfaRequired, setMfaRequired] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await apiClient.post('/auth/login', {
        username,
        password,
        ...(totpCode.trim() ? { totp_code: totpCode.trim() } : {}),
      });
      const { data } = await apiClient.get<UserProfile>('/users/me');
      setPassword('');
      setTotpCode('');
      setMfaRequired(false);
      onLogin(data);
      navigate('/cases', { replace: true });
    } catch (requestError) {
      const msg = errorMessage(requestError);
      if (msg === 'MFA_REQUIRED') {
        setMfaRequired(true);
        setError('Enter the 6-digit 2FA authenticator code for this account.');
      } else {
        setError(msg);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="tt-auth-bg grid min-h-screen lg:grid-cols-[1.15fr_1fr]">
      {/* Left Tactical Visual Briefing */}
      <div className="relative hidden flex-col justify-between overflow-hidden border-r border-cyan-500/15 p-10 text-slate-200 lg:flex">
        <div className="flex items-center gap-3">
          <span className="flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-400/40 bg-cyan-500/10 text-cyan-300">
            <Radio className="h-5 w-5" />
          </span>
          <div>
            <div className="text-lg font-black tracking-wider text-white">TRACE-TEL</div>
            <div className="font-mono text-[11px] tracking-widest text-cyan-400">TELECOM FORENSIC WORKBENCH</div>
          </div>
        </div>

        {/* Custom Inline SVG Signal-Radar Graphic (100% air-gapped) */}
        <div className="my-auto flex flex-col items-center justify-center py-8">
          <div className="relative h-72 w-72">
            <svg viewBox="0 0 280 280" className="h-full w-full" aria-hidden="true">
              <defs>
                <radialGradient id="radarGlow" cx="50%" cy="50%" r="50%">
                  <stop offset="0%" stopColor="#22d3ee" stopOpacity="0.22" />
                  <stop offset="100%" stopColor="#020611" stopOpacity="0" />
                </radialGradient>
                <linearGradient id="sweepGrad" x1="50%" y1="50%" x2="100%" y2="20%">
                  <stop offset="0%" stopColor="#22d3ee" stopOpacity="0.45" />
                  <stop offset="100%" stopColor="#22d3ee" stopOpacity="0" />
                </linearGradient>
              </defs>
              <circle cx="140" cy="140" r="130" fill="url(#radarGlow)" />
              <circle cx="140" cy="140" r="122" fill="none" stroke="#164e63" strokeWidth="1" strokeDasharray="4 4" />
              <circle cx="140" cy="140" r="88" fill="none" stroke="#155e75" strokeWidth="1" />
              <circle cx="140" cy="140" r="52" fill="none" stroke="#0891b2" strokeWidth="1" strokeDasharray="2 3" />
              <line x1="18" y1="140" x2="262" y2="140" stroke="#0e7490" strokeOpacity="0.4" strokeWidth="1" />
              <line x1="140" y1="18" x2="140" y2="262" stroke="#0e7490" strokeOpacity="0.4" strokeWidth="1" />

              <g className="tt-radar-sweep">
                <path d="M140,140 L140,18 A122,122 0 0,1 246,79 Z" fill="url(#sweepGrad)" />
                <line x1="140" y1="140" x2="140" y2="18" stroke="#22d3ee" strokeWidth="1.5" />
              </g>

              {/* Signal links */}
              <line x1="140" y1="140" x2="78" y2="80" stroke="#38bdf8" strokeOpacity="0.65" strokeWidth="1.2" strokeDasharray="3 3" />
              <line x1="140" y1="140" x2="210" y2="102" stroke="#10b981" strokeOpacity="0.65" strokeWidth="1.2" strokeDasharray="3 3" />
              <line x1="140" y1="140" x2="102" y2="205" stroke="#a78bfa" strokeOpacity="0.65" strokeWidth="1.2" strokeDasharray="3 3" />
              <line x1="140" y1="140" x2="195" y2="198" stroke="#f59e0b" strokeOpacity="0.7" strokeWidth="1.2" />

              {/* Center core + satellite nodes with beacon ripples */}
              <circle cx="140" cy="140" r="10" fill="none" stroke="#22d3ee" strokeWidth="1.5" className="tt-beacon" />
              <circle cx="140" cy="140" r="7" fill="#22d3ee" />
              <circle cx="78" cy="80" r="7" fill="none" stroke="#38bdf8" strokeWidth="1.2" className="tt-beacon" />
              <circle cx="78" cy="80" r="5" fill="#38bdf8" />
              <circle cx="210" cy="102" r="7" fill="none" stroke="#10b981" strokeWidth="1.2" className="tt-beacon" style={{ animationDelay: '0.6s' }} />
              <circle cx="210" cy="102" r="5" fill="#10b981" />
              <circle cx="102" cy="205" r="7" fill="none" stroke="#a78bfa" strokeWidth="1.2" className="tt-beacon" style={{ animationDelay: '1.2s' }} />
              <circle cx="102" cy="205" r="5" fill="#a78bfa" />
              <circle cx="195" cy="198" r="7" fill="none" stroke="#f59e0b" strokeWidth="1.2" className="tt-beacon" style={{ animationDelay: '1.8s' }} />
              <circle cx="195" cy="198" r="5" fill="#f59e0b" />
            </svg>
          </div>

          <div className="mt-4 max-w-md text-center">
            <h1 className="text-2xl font-bold tracking-tight text-white">
              Unified CDR, IPDR &amp; Tower Dump Analysis
            </h1>
            <p className="mt-2 text-sm leading-relaxed text-slate-400">
              Ingest multi-operator telecom records, map cell-site trajectories offline, uncover cross-dataset links, and export tamper-checked case dossiers.
            </p>
          </div>
        </div>

        <div className="grid grid-cols-3 gap-3 text-xs">
          {[
            ['Evidence Vault', 'Immutable SHA-256'],
            ['Analytics Engine', 'Polars + DuckDB'],
            ['Deployment', '100% Air-Gapped'],
          ].map(([k, v]) => (
            <div key={k} className="rounded-lg border border-cyan-500/20 bg-slate-900/60 p-3">
              <div className="font-mono text-[10px] uppercase tracking-wider text-cyan-400">{k}</div>
              <div className="mt-1 font-semibold text-white">{v}</div>
            </div>
          ))}
        </div>
      </div>

      {/* Right Sign-in Terminal */}
      <div className="flex items-center justify-center px-6 py-12">
        <div className="tt-enter w-full max-w-md space-y-6">
          <div className="text-center lg:text-left">
            <span className="inline-flex items-center gap-2 rounded-full border border-emerald-500/40 bg-emerald-950/70 px-3 py-1 text-[11px] font-bold tracking-widest text-emerald-300">
              <span className="h-2 w-2 animate-pulse rounded-full bg-emerald-400" />
              AIR-GAPPED LOCAL MODE
            </span>
            <h2 className="mt-4 text-2xl font-bold tracking-tight text-white">Investigator Terminal</h2>
            <p className="mt-1 text-sm text-slate-400">Authenticate to access assigned investigation cases.</p>
          </div>

          <form
            onSubmit={submit}
            className="tt-brackets space-y-4 rounded-xl border border-cyan-500/25 bg-[#07101f]/90 p-6 shadow-2xl backdrop-blur-xl"
          >
            <div className="flex items-center justify-between border-b border-slate-800 pb-3">
              <span className="font-mono text-xs uppercase tracking-wider text-cyan-300">Session Access</span>
              <Lock className="h-4 w-4 text-cyan-400" />
            </div>
            {error && <Message>{error}</Message>}
            <label className="block text-xs font-medium text-slate-300">
              Username
              <input
                className="mt-1.5 w-full rounded-lg border border-slate-700 bg-[#040914] px-3.5 py-2.5 text-sm text-white placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none focus:ring-2 focus:ring-cyan-500/25"
                autoComplete="username"
                required
                value={username}
                onChange={(event) => setUsername(event.target.value)}
              />
            </label>
            <label className="block text-xs font-medium text-slate-300">
              Password
              <div className="relative mt-1.5">
                <input
                  className="w-full rounded-lg border border-slate-700 bg-[#040914] py-2.5 pl-3.5 pr-10 text-sm text-white placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none focus:ring-2 focus:ring-cyan-500/25"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete="current-password"
                  required
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  className="absolute inset-y-0 right-0 flex items-center px-3 text-slate-400 transition-colors hover:text-cyan-300"
                >
                  {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
            </label>
            {mfaRequired && (
              <label className="block text-xs font-medium text-cyan-300">
                2FA Authenticator Code (6 digits)
                <input
                  className="mt-1.5 w-full rounded-lg border border-cyan-500/50 bg-[#040914] px-3.5 py-2.5 font-mono text-sm tracking-widest text-white placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none focus:ring-2 focus:ring-cyan-500/25"
                  inputMode="numeric"
                  maxLength={6}
                  placeholder="123456"
                  required
                  autoFocus
                  value={totpCode}
                  onChange={(event) => setTotpCode(event.target.value)}
                />
              </label>
            )}
            <button className={`${primaryButton} w-full py-2.5`} disabled={busy}>
              {busy && <Loader2 className="h-4 w-4 animate-spin" />}
              {busy ? 'Authenticating…' : 'Sign in'}
            </button>
            <p className="text-center font-mono text-[11px] text-slate-500">
              HttpOnly JWT · RBAC · SHA-256 Hash-Chained Audit
            </p>
          </form>
        </div>
      </div>
    </div>
  );
}

function SidebarNav({
  profile,
  open,
  onClose,
}: {
  profile: UserProfile;
  open: boolean;
  onClose: () => void;
}) {
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const caseMatch = location.pathname.match(/^\/cases\/([^/]+)$/);
  const activeCaseId = caseMatch ? caseMatch[1] : null;
  const activeTab = (searchParams.get('tab') as CaseTab) || 'evidence';
  const activeView = (searchParams.get('view') as AnalyticsView) || 'summary';

  const navItemClass = (isActive: boolean) =>
    `flex items-center gap-2.5 rounded-lg px-3 py-2 text-xs font-medium transition ${
      isActive
        ? 'border-l-2 border-cyan-400 bg-cyan-500/15 text-cyan-700 dark:text-cyan-200'
        : 'text-slate-600 hover:bg-slate-200/60 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800/70 dark:hover:text-slate-100'
    }`;

  const content = (
    <div className="flex h-full flex-col justify-between p-4">
      <div className="space-y-6">
        <Link to="/cases" onClick={onClose} className="flex items-center gap-2.5 px-1">
          <span className="flex h-9 w-9 items-center justify-center rounded-lg border border-cyan-500/30 bg-gradient-to-br from-cyan-600 to-sky-700 text-white shadow-sm">
            <Radio className="h-4 w-4" />
          </span>
          <span className="leading-none">
            <span className="block text-sm font-black tracking-wider text-slate-900 dark:text-white">
              TRACE-TEL
            </span>
            <span className="mt-1 flex items-center gap-1 font-mono text-[10px] tracking-widest text-emerald-600 dark:text-emerald-400">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-500" />
              LOCAL CORE
            </span>
          </span>
        </Link>

        <div>
          <div className="mb-2 px-3 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-400">
            Command
          </div>
          <nav className="space-y-1">
            <Link to="/cases" onClick={onClose} className={navItemClass(location.pathname === '/cases')}>
              <FolderKanban className="h-4 w-4" />
              Investigation Cases
            </Link>
            {(profile.role === 'ADMIN' || profile.role === 'AUDITOR') && (
              <Link to="/audit" onClick={onClose} className={navItemClass(location.pathname === '/audit')}>
                <ShieldCheck className="h-4 w-4" />
                Audit Chain
              </Link>
            )}
          </nav>
        </div>

        {activeCaseId && (
          <>
            <div>
              <div className="mb-2 px-3 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-400">
                Case Workspace
              </div>
              <nav className="space-y-1">
                {(
                  [
                    ['evidence', 'Evidence Vault', <FileSpreadsheet key="e" className="h-4 w-4" />],
                    ['findings', 'Correlation Triage', <GitCompare key="f" className="h-4 w-4" />],
                    ['notes', 'Notes & Bookmarks', <BookmarkCheck key="n" className="h-4 w-4" />],
                    ['reports', 'Export Dossier', <FileCheck2 key="r" className="h-4 w-4" />],
                  ] as const
                ).map(([tabKey, label, icon]) => (
                  <Link
                    key={tabKey}
                    to={`/cases/${activeCaseId}?tab=${tabKey}`}
                    onClick={onClose}
                    className={navItemClass(activeTab === tabKey)}
                  >
                    {icon}
                    {label}
                  </Link>
                ))}
              </nav>
            </div>

            <div>
              <div className="mb-2 px-3 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-400">
                Intel Studio
              </div>
              <nav className="space-y-1">
                {(
                  [
                    ['summary', 'Case Summary', <Database key="s" className="h-3.5 w-3.5" />],
                    ['suspect', 'Suspect 360°', <UserCheck key="su" className="h-3.5 w-3.5" />],
                    ['charts', 'Charts & Patterns', <Activity key="c" className="h-3.5 w-3.5" />],
                    ['graph', 'Link Graph', <Network key="g" className="h-3.5 w-3.5" />],
                    ['map', 'Tower Map', <MapPin key="m" className="h-3.5 w-3.5" />],
                    ['compare', 'Compare Numbers', <GitCompareArrows key="cp" className="h-3.5 w-3.5" />],
                    ['timeline', 'Unified Timeline', <Clock key="t" className="h-3.5 w-3.5" />],
                    ['cdr', 'CDR Contacts', <Phone key="cd" className="h-3.5 w-3.5" />],
                    ['ipdr', 'IPDR Endpoints', <Globe key="ip" className="h-3.5 w-3.5" />],
                    ['tower', 'Tower Hits', <Radio key="tw" className="h-3.5 w-3.5" />],
                    ['imei', 'Shadow / IMEI Tracker', <Smartphone key="imei" className="h-3.5 w-3.5" />],
                  ] as const
                ).map(([viewKey, label, icon]) => (
                  <Link
                    key={viewKey}
                    to={`/cases/${activeCaseId}?tab=analytics&view=${viewKey}`}
                    onClick={onClose}
                    className={navItemClass(activeTab === 'analytics' && activeView === viewKey)}
                  >
                    {icon}
                    {label}
                  </Link>
                ))}
              </nav>
            </div>
          </>
        )}
      </div>

      <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 p-3 text-[11px]">
        <div className="flex items-center gap-1.5 font-mono font-semibold text-emerald-700 dark:text-emerald-300">
          <CheckCircle2 className="h-3.5 w-3.5" />
          AIR-GAPPED INTEGRITY
        </div>
        <p className="mt-1 text-slate-500">Zero external calls · Evidence hashed on intake.</p>
      </div>
    </div>
  );

  return (
    <>
      <aside className="hidden w-64 shrink-0 border-r border-slate-200/90 bg-white/80 backdrop-blur-xl dark:border-slate-800/90 dark:bg-[#050b16]/90 lg:block">
        <div className="sticky top-0 h-screen overflow-y-auto">{content}</div>
      </aside>
      {open && (
        <div className="fixed inset-0 z-40 flex lg:hidden">
          <div className="fixed inset-0 bg-slate-950/70 backdrop-blur-sm" onClick={onClose} />
          <aside className="relative z-50 h-full w-72 overflow-y-auto border-r border-slate-800 bg-white dark:bg-[#050b16]">
            <button
              type="button"
              className="absolute right-3 top-3 rounded-lg p-1.5 text-slate-400 hover:bg-slate-800"
              onClick={onClose}
              aria-label="Close navigation"
            >
              <X className="h-4 w-4" />
            </button>
            {content}
          </aside>
        </div>
      )}
    </>
  );
}

function TopCommandBar({
  profile,
  darkMode,
  onToggleTheme,
  onLogout,
  onOpenMenu,
}: {
  profile: UserProfile;
  darkMode: boolean;
  onToggleTheme: () => void;
  onLogout: () => void;
  onOpenMenu: () => void;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const [quickQuery, setQuickQuery] = useState('');
  const [quickSuggestions, setQuickSuggestions] = useState<EntitySuggestion[]>([]);
  const [showMfaModal, setShowMfaModal] = useState(false);
  const caseMatch = location.pathname.match(/^\/cases\/([^/]+)$/);
  const activeCaseId = caseMatch ? caseMatch[1] : null;

  useEffect(() => {
    if (!activeCaseId || quickQuery.trim().length < 2) {
      setQuickSuggestions([]);
      return;
    }
    const timeout = window.setTimeout(async () => {
      try {
        const { data } = await apiClient.get<EntitySuggestionResult>(
          `/cases/${activeCaseId}/entities/suggest`,
          { params: { q: quickQuery.trim(), limit: 8 } },
        );
        setQuickSuggestions(data.items);
      } catch {
        setQuickSuggestions([]);
      }
    }, 180);
    return () => window.clearTimeout(timeout);
  }, [activeCaseId, quickQuery]);

  function jumpToSubscriber(event: FormEvent) {
    event.preventDefault();
    if (!activeCaseId || !quickQuery.trim()) return;
    navigate(`/cases/${activeCaseId}?tab=analytics&view=suspect&sub=${encodeURIComponent(quickQuery.trim())}`);
    setQuickQuery('');
  }

  return (
    <header className="sticky top-0 z-20 border-b border-slate-200/80 bg-white/80 backdrop-blur-lg dark:border-slate-800/90 dark:bg-[#050b16]/85">
      <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-3 px-4 py-2.5 sm:px-6">
        <div className="flex items-center gap-2.5">
          <button
            type="button"
            className={`${compactSecondaryButton} lg:hidden`}
            onClick={onOpenMenu}
            aria-label="Open navigation"
          >
            <Menu className="h-4 w-4" />
          </button>
          {activeCaseId ? (
            <form onSubmit={jumpToSubscriber} className="hidden items-center gap-2 sm:flex">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
                <input
                  id="quick-subscriber-search"
                  name="quick_subscriber_search"
                  className="w-44 xl:w-64 rounded-lg border border-slate-300/90 bg-white/90 py-1.5 pl-8 pr-3 font-mono text-xs text-slate-900 placeholder:text-slate-400 focus:border-cyan-500 focus:outline-none dark:border-slate-700 dark:bg-[#030712] dark:text-slate-100"
                  placeholder="Jump to subscriber…"
                  value={quickQuery}
                  onChange={(e) => setQuickQuery(e.target.value)}
                  list="trace-entity-suggestions"
                />
                <datalist id="trace-entity-suggestions">
                  {quickSuggestions.map((item) => (
                    <option key={`${item.kind}-${item.value}`} value={item.value}>
                      {item.kind}
                    </option>
                  ))}
                </datalist>
              </div>
              <button className={`${compactSecondaryButton} whitespace-nowrap`} disabled={!quickQuery.trim()}>
                Trace
              </button>
            </form>
          ) : (
            <div className="font-mono text-xs text-slate-500">
              WORKSTATION / <span className="text-cyan-600 dark:text-cyan-400">OPERATIONS</span>
            </div>
          )}
        </div>

        <div className="flex items-center gap-2 text-xs">
          <button
            type="button"
            className={`${compactSecondaryButton} whitespace-nowrap`}
            onClick={() => setShowMfaModal(true)}
            title="Configure 2-Step Verification (TOTP 2FA)"
          >
            <ShieldCheck className="h-3.5 w-3.5 text-cyan-500" />
            <span className="hidden sm:inline">2FA</span>
          </button>
          <button
            type="button"
            className={`${compactSecondaryButton} whitespace-nowrap`}
            aria-label={`Switch to ${darkMode ? 'light' : 'dark'} theme`}
            onClick={onToggleTheme}
          >
            {darkMode ? <Sun className="h-3.5 w-3.5 text-amber-400" /> : <Moon className="h-3.5 w-3.5 text-slate-600" />}
            <span className="hidden sm:inline">{darkMode ? 'Daylight' : 'Tactical Dark'}</span>
          </button>
          <span className="hidden items-center gap-2 whitespace-nowrap rounded-lg border border-slate-200 bg-slate-100/70 px-2.5 py-1.5 dark:border-slate-800 dark:bg-[#0a1324] xl:inline-flex">
            <span className="font-medium">{profile.full_name || profile.username}</span>
            <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-700 dark:text-cyan-300">
              {profile.role}
            </span>
          </span>
          <button className={`${compactSecondaryButton} whitespace-nowrap`} onClick={onLogout}>
            <LogOut className="h-3.5 w-3.5" />
            Sign out
          </button>
        </div>
      </div>
      {showMfaModal && <MfaSetupModal onClose={() => setShowMfaModal(false)} />}
    </header>
  );
}

function CaseListPage({ profile }: { profile: UserProfile }) {
  const navigate = useNavigate();
  const [cases, setCases] = useState<CaseRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [creating, setCreating] = useState(false);
  const [loadingDemo, setLoadingDemo] = useState(false);
  const [searchText, setSearchText] = useState('');
  const canCreate = profile.role === 'ADMIN' || profile.role === 'SUPERVISOR';

  async function reload() {
    setLoading(true);
    setError('');
    try {
      const { data } = await apiClient.get<CaseRecord[]>('/cases');
      setCases(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void reload();
  }, []);

  async function createCase(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setCreating(true);
    setError('');
    const form = new FormData(event.currentTarget);
    try {
      const { data } = await apiClient.post<CaseRecord>('/cases', {
        case_number: String(form.get('case_number')).trim(),
        title: String(form.get('title')).trim(),
        description: String(form.get('description')).trim() || null,
      });
      navigate(`/cases/${data.case_id}`);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setCreating(false);
    }
  }

  async function loadDemoCase() {
    setLoadingDemo(true);
    setError('');
    try {
      const { data } = await apiClient.post<DemoGenerateResult>(
        '/demo/generate',
        { volume: 'small', seed: 42, auto_ingest: true },
        { timeout: 120_000 },
      );
      navigate(`/cases/${data.case_id}?tab=analytics&view=charts`);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoadingDemo(false);
    }
  }

  const openCount = cases.filter((c) => c.status === 'OPEN').length;
  const filteredCases = cases.filter((item) => {
    const q = searchText.trim().toLowerCase();
    if (!q) return true;
    return (
      item.title.toLowerCase().includes(q) ||
      item.case_number.toLowerCase().includes(q)
    );
  });

  return (
    <section className={`${shellClass} tt-enter space-y-6`}>
      {/* Operations Banner */}
      <div className={`${heroCardClass} ${loadingDemo ? 'tt-scan-line' : ''} grid gap-6 lg:grid-cols-[1.4fr_1fr] lg:items-center`}>
        <div>
          <div className="inline-flex items-center gap-2 font-mono text-[11px] font-semibold uppercase tracking-widest text-cyan-600 dark:text-cyan-400">
            <Radio className="h-3.5 w-3.5" /> Investigation Command Center
          </div>
          <h1 className="mt-1.5 text-2xl font-bold tracking-tight sm:text-3xl">
            Active Forensic Dossiers
          </h1>
          <p className="mt-1.5 max-w-2xl text-sm text-slate-600 dark:text-slate-300">
            Select an authorized investigation workspace or spin up the pre-seeded Operation Midnight dataset with CDR, IPDR, Tower Dump, and cell-site coordinates ready to explore.
          </p>
          {canCreate && (
            <div className="mt-4 flex flex-wrap gap-3">
              <button
                type="button"
                className={primaryButton}
                onClick={() => void loadDemoCase()}
                disabled={loadingDemo}
              >
                {loadingDemo ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
                {loadingDemo ? 'Deploying Demo Case…' : 'Launch Operation Midnight Demo'}
              </button>
            </div>
          )}
        </div>

        <div className="grid grid-cols-3 gap-3">
          <div className={subCardClass}>
            <div className="font-mono text-[10px] uppercase tracking-wider text-slate-500">Total Cases</div>
            <div className="mt-1 text-2xl font-bold tabular-nums">{cases.length}</div>
          </div>
          <div className={subCardClass}>
            <div className="font-mono text-[10px] uppercase tracking-wider text-slate-500">Open</div>
            <div className="mt-1 text-2xl font-bold tabular-nums text-emerald-500">{openCount}</div>
          </div>
          <div className={subCardClass}>
            <div className="font-mono text-[10px] uppercase tracking-wider text-slate-500">Posture</div>
            <div className="mt-1 text-sm font-bold text-cyan-500">Offline</div>
          </div>
        </div>
      </div>

      {error && <Message>{error}</Message>}

      {canCreate && (
        <form onSubmit={createCase} className={`${cardClass} grid gap-3 md:grid-cols-[1fr_1.4fr_1.4fr_auto] md:items-end`}>
          <div className="flex items-center gap-2 font-semibold md:col-span-4">
            <FolderPlus className="h-4 w-4 text-cyan-500" />
            <h2>Open New Investigation Case</h2>
          </div>
          <input className={`${inputClass} font-mono`} name="case_number" required maxLength={100} placeholder="Case ID (e.g. CASE-2026-01)" aria-label="Case number" />
          <input className={inputClass} name="title" required maxLength={500} placeholder="Investigation title" aria-label="Case title" />
          <input className={inputClass} name="description" placeholder="Brief summary (optional)" aria-label="Description" />
          <button className={primaryButton} disabled={creating}>{creating ? 'Creating…' : 'Create case'}</button>
        </form>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-mono text-xs font-semibold uppercase tracking-widest text-slate-500">
          Assigned Case Files ({filteredCases.length})
        </h2>
        <div className="relative w-full sm:w-72">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-400" />
          <input
            className={`${inputClass} pl-8`}
            placeholder="Filter by case ID or title…"
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
          />
        </div>
      </div>

      {loading ? (
        <p role="status" className="text-sm text-slate-500">Loading cases…</p>
      ) : filteredCases.length === 0 ? (
        <div className={cardClass}>
          <p className="text-sm text-slate-500">
            {cases.length === 0
              ? 'No cases are currently assigned to this account.'
              : 'No cases match that filter.'}
          </p>
        </div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {filteredCases.map((item, idx) => (
            <Link
              key={item.case_id}
              to={`/cases/${item.case_id}`}
              style={{ animationDelay: `${Math.min(idx * 45, 320)}ms` }}
              className={`${cardClass} tt-brackets tt-enter group flex flex-col justify-between transition-all duration-200 hover:-translate-y-1 hover:border-cyan-400/60`}
            >
              <div>
                <div className="flex items-start justify-between gap-3">
                  <span className="rounded bg-cyan-500/10 px-2 py-0.5 font-mono text-[11px] font-semibold text-cyan-700 dark:text-cyan-300">
                    {item.case_number}
                  </span>
                  <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 dark:text-emerald-300">
                    {item.status}
                  </span>
                </div>
                <h3 className="mt-3 text-lg font-semibold group-hover:text-cyan-600 dark:group-hover:text-cyan-300">
                  {item.title}
                </h3>
              </div>
              <div className="mt-5 flex items-center justify-between border-t border-slate-200/70 pt-3 text-xs text-slate-500 dark:border-slate-800">
                <span>{new Date(item.created_at).toLocaleDateString()}</span>
                <span className="inline-flex items-center gap-1 font-medium text-cyan-600 dark:text-cyan-400">
                  Enter Workspace <ArrowRight className="h-3.5 w-3.5 transition group-hover:translate-x-0.5" />
                </span>
              </div>
            </Link>
          ))}
        </div>
      )}
    </section>
  );
}

function CaseDetailPage({ profile }: { profile: UserProfile }) {
  const { caseId = '' } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const [caseRecord, setCaseRecord] = useState<CaseRecord | null>(null);
  const [error, setError] = useState('');

  const tab = (searchParams.get('tab') as CaseTab) || 'evidence';
  const viewParam = (searchParams.get('view') as AnalyticsView) || 'summary';
  const subParam = searchParams.get('sub') || '';

  function setTab(nextTab: CaseTab, nextView?: AnalyticsView, nextSub?: string) {
    const next = new URLSearchParams();
    next.set('tab', nextTab);
    if (nextTab === 'analytics') {
      next.set('view', nextView || viewParam || 'summary');
      if (nextSub) next.set('sub', nextSub);
    }
    setSearchParams(next);
  }

  useEffect(() => {
    let active = true;
    apiClient.get<CaseRecord>(`/cases/${caseId}`)
      .then(({ data }) => { if (active) setCaseRecord(data); })
      .catch((requestError: unknown) => { if (active) setError(errorMessage(requestError)); });
    return () => { active = false; };
  }, [caseId]);

  if (error) return <section className={shellClass}><Message>{error}</Message></section>;
  if (!caseRecord) return <section className={shellClass}><p role="status">Loading case…</p></section>;

  const tabs: { id: CaseTab; label: string; icon: ReactNode }[] = [
    { id: 'evidence', label: 'Evidence Vault', icon: <FileSpreadsheet className="h-4 w-4" /> },
    { id: 'analytics', label: 'Intel Studio', icon: <BarChart3 className="h-4 w-4" /> },
    { id: 'findings', label: 'Correlation Triage', icon: <GitCompare className="h-4 w-4" /> },
    { id: 'notes', label: 'Case Logbook', icon: <BookmarkCheck className="h-4 w-4" /> },
    { id: 'reports', label: 'Export Dossier', icon: <FileCheck2 className="h-4 w-4" /> },
  ];

  return (
    <section className={`${shellClass} tt-enter space-y-5`}>
      <div className={heroCardClass}>
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <Link className="inline-flex items-center gap-1 font-mono text-xs text-cyan-600 hover:underline dark:text-cyan-400" to="/cases">
              <ArrowLeft className="h-3.5 w-3.5" /> ALL CASES
            </Link>
            <h1 className="mt-1.5 text-2xl font-bold tracking-tight">{caseRecord.title}</h1>
          </div>
          <div className="flex items-center gap-2 text-xs">
            <span className="rounded-md bg-cyan-500/10 px-2.5 py-1 font-mono font-semibold text-cyan-700 dark:text-cyan-300">
              {caseRecord.case_number}
            </span>
            <span className="rounded-full border border-emerald-500/35 bg-emerald-500/10 px-3 py-1 font-semibold text-emerald-700 dark:text-emerald-300">
              {caseRecord.status}
            </span>
          </div>
        </div>

        <div role="tablist" aria-label="Case sections" className="mt-5 flex flex-wrap gap-2 border-t border-slate-200/70 pt-4 dark:border-slate-800">
          {tabs.map((item) => (
            <button
              key={item.id}
              role="tab"
              aria-selected={tab === item.id}
              className={tab === item.id ? primaryButton : secondaryButton}
              onClick={() => setTab(item.id)}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'evidence' && (
        <EvidencePanel
          caseId={caseId}
          canInvestigate={['ADMIN', 'SUPERVISOR', 'INVESTIGATOR'].includes(profile.role)}
        />
      )}
      {tab === 'analytics' && (
        <AnalyticsPanel
          caseId={caseId}
          view={viewParam}
          onChangeView={(nextView, nextSub) => setTab('analytics', nextView, nextSub ?? subParam)}
          initialSubscriber={subParam}
        />
      )}
      {tab === 'findings' && (
        <FindingsPanel
          caseId={caseId}
          canReview={['ADMIN', 'SUPERVISOR', 'INVESTIGATOR'].includes(profile.role)}
        />
      )}
      {tab === 'notes' && (
        <CaseNotesPanel
          caseId={caseId}
          canEdit={['ADMIN', 'SUPERVISOR', 'INVESTIGATOR'].includes(profile.role)}
          onJumpToEntity={(entityValue) => setTab('analytics', 'timeline', entityValue)}
        />
      )}
      {tab === 'reports' && (
        <ReportsPanel
          caseId={caseId}
          canGenerate={['ADMIN', 'SUPERVISOR', 'INVESTIGATOR'].includes(profile.role)}
        />
      )}
    </section>
  );
}

function EvidencePanel({ caseId, canInvestigate }: { caseId: string; canInvestigate: boolean }) {
  const [files, setFiles] = useState<EvidenceFile[]>([]);
  const [cellSites, setCellSites] = useState<CellSitePage | null>(null);
  const [datasetType, setDatasetType] = useState('CDR');
  const [templates, setTemplates] = useState<ParserTemplate[]>([]);
  const [selectedTemplate, setSelectedTemplate] = useState('');
  const [pickedFile, setPickedFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [selectedFile, setSelectedFile] = useState('');
  const [mappings, setMappings] = useState<ColumnMapping[]>([]);
  const [canonicalFields, setCanonicalFields] = useState<string[]>([]);
  const [quality, setQuality] = useState<QualityReport | null>(null);
  const [viewingFile, setViewingFile] = useState<EvidenceFile | null>(null);
  const [templateName, setTemplateName] = useState('');
  const [timezone, setTimezone] = useState('');

  async function reload() {
    try {
      const [evidenceResponse, cellSiteResponse] = await Promise.all([
        apiClient.get<EvidenceFile[]>(`/cases/${caseId}/evidence`),
        apiClient.get<CellSitePage>(`/cases/${caseId}/cell-sites`, {
          params: { page: 1, page_size: 100 },
        }),
      ]);
      setFiles(evidenceResponse.data);
      setCellSites(cellSiteResponse.data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  useEffect(() => { void reload(); }, [caseId]);

  useEffect(() => {
    if (datasetType === 'CELL_SITE') {
      setTemplates([]);
      setSelectedTemplate('');
      return;
    }
    let active = true;
    apiClient.get<ParserTemplate[]>(`/cases/${caseId}/parser-templates`, {
      params: { dataset_type: datasetType },
    })
      .then(({ data }) => {
        if (!active) return;
        setTemplates(data);
        if (!data.some((item) => item.template_id === selectedTemplate)) {
          setSelectedTemplate('');
        }
      })
      .catch((requestError: unknown) => {
        if (active) setError(errorMessage(requestError));
      });
    return () => { active = false; };
  }, [caseId, datasetType]);

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const inputFile = (form.elements.namedItem('evidence_file') as HTMLInputElement).files?.[0];
    const file = pickedFile || inputFile;
    if (!file) return;
    setBusy(true);
    setError('');
    setNotice('');
    setTimezone('');
    const payload = new FormData();
    payload.append('file', file);
    try {
      if (datasetType === 'CELL_SITE') {
        const { data } = await apiClient.post<{
          upserted: number;
          sha256_hash: string;
        }>(`/cases/${caseId}/cell-sites/import`, payload, { timeout: 10 * 60 * 1000 });
        setSelectedFile('');
        setMappings([]);
        setNotice(`Imported ${data.upserted} cell-site reference records (SHA-256 ${data.sha256_hash.slice(0, 12)}…).`);
        await reload();
      } else {
        payload.append('dataset_type', datasetType);
        if (selectedTemplate) payload.append('template_id', selectedTemplate);
        const { data } = await apiClient.post<{
          file_id: string;
          original_filename: string;
          proposed_mappings: ColumnMapping[];
        }>(`/cases/${caseId}/evidence/upload`, payload, { timeout: 10 * 60 * 1000 });
        setSelectedFile(data.file_id);
        setMappings(data.proposed_mappings);
        const schema = await apiClient.get<string[]>(`/cases/${caseId}/schema/${datasetType}`);
        setCanonicalFields(schema.data);
        setNotice(`Uploaded ${data.original_filename}. Confirm column mappings below after review.`);
        await reload();
      }
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
      setPickedFile(null);
      form.reset();
    }
  }

  function handleDrop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    setDragging(false);
    const dropped = event.dataTransfer.files?.[0];
    if (dropped) setPickedFile(dropped);
  }

  async function openMapping(fileId: string, type: string | null) {
    setBusy(true);
    setError('');
    setQuality(null);
    setTimezone('');
    try {
      const [preview, schema] = await Promise.all([
        apiClient.get<MappingPreview>(`/cases/${caseId}/evidence/${fileId}/mapping-preview`),
        apiClient.get<string[]>(`/cases/${caseId}/schema/${type || 'CDR'}`),
      ]);
      setSelectedFile(fileId);
      setMappings(preview.data.proposed_mappings);
      setCanonicalFields(schema.data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function confirmMapping(event: FormEvent) {
    event.preventDefault();
    if (!selectedFile) return;
    setBusy(true);
    setError('');
    try {
      await apiClient.post(`/cases/${caseId}/evidence/${selectedFile}/confirm-mapping`, {
        column_mappings: mappings,
        save_as_template: templateName.trim().length > 0,
        template_name: templateName.trim() || null,
        timezone_default: timezone.trim() || null,
      });
      setNotice('Mapping confirmed. Normalized records and quality counts were refreshed.');
      setTemplateName('');
      setTimezone('');
      await reload();
      const { data: updatedTemplates } = await apiClient.get<ParserTemplate[]>(
        `/cases/${caseId}/parser-templates`,
        { params: { dataset_type: files.find((item) => item.file_id === selectedFile)?.dataset_type || datasetType } },
      );
      setTemplates(updatedTemplates);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function loadQuality(fileId: string) {
    setError('');
    try {
      const { data } = await apiClient.get<QualityReport>(`/cases/${caseId}/evidence/${fileId}/quality-report`);
      setQuality(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  const datasetCards = [
    { id: 'CDR', title: 'CDR', desc: 'Call logs, A/B party, IMEI' },
    { id: 'IPDR', title: 'IPDR', desc: 'Data sessions, IPs & ports' },
    { id: 'TOWER', title: 'Tower Dump', desc: 'Cell sightings & timestamps' },
    { id: 'CELL_SITE', title: 'Cell-Site Ref', desc: 'Tower lat/lon & azimuths' },
  ];

  return (
    <div className="space-y-5">
      {error && <Message>{error}</Message>}
      {notice && <Message kind="info">{notice}</Message>}

      {canInvestigate && (
        <form onSubmit={upload} className={`${cardClass} space-y-4`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Evidence Intake &amp; Vault Ingestion</h2>
            <span className="font-mono text-[11px] text-slate-500">Immutable SHA-256 on receipt</span>
          </div>

          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
            {datasetCards.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setDatasetType(item.id);
                  setSelectedTemplate('');
                }}
                className={`rounded-lg border p-3 text-left transition ${
                  datasetType === item.id
                    ? 'border-cyan-500 bg-cyan-500/10 ring-1 ring-cyan-500/40'
                    : 'border-slate-200 hover:border-slate-300 dark:border-slate-800 dark:hover:border-slate-700'
                }`}
              >
                <div className="font-mono text-xs font-bold text-cyan-600 dark:text-cyan-400">{item.title}</div>
                <div className="mt-0.5 text-xs text-slate-500">{item.desc}</div>
              </button>
            ))}
          </div>

          <label
            onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={handleDrop}
            className={`flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed p-6 text-center transition ${
              dragging
                ? 'border-cyan-400 bg-cyan-500/10'
                : 'border-slate-300 hover:border-cyan-500/50 dark:border-slate-700 dark:bg-[#050b16]/60'
            }`}
          >
            <UploadCloud className={`h-8 w-8 transition-transform duration-200 ${dragging ? '-translate-y-1 scale-110 text-cyan-400' : 'text-cyan-500'}`} />
            <div className="mt-2 text-sm font-medium">
              {pickedFile ? (
                <span className="font-mono text-cyan-600 dark:text-cyan-300">
                  Selected: {pickedFile.name} ({Math.round(pickedFile.size / 1024)} KB)
                </span>
              ) : (
                <>Drag &amp; drop a CSV or Excel file here, or <span className="text-cyan-600 underline dark:text-cyan-400">browse</span></>
              )}
            </div>
            <div className="mt-1 text-xs text-slate-500">Supports .csv, .tsv, .txt, .xlsx, .xls, .zip</div>
            <input
              className="sr-only"
              name="evidence_file"
              type="file"
              accept=".csv,.tsv,.txt,.xlsx,.xls,.zip"
              required={!pickedFile}
              onChange={(e) => setPickedFile(e.target.files?.[0] || null)}
            />
          </label>

          <div className="grid gap-3 md:grid-cols-[1fr_auto] md:items-end">
            <label className="text-xs font-medium text-slate-600 dark:text-slate-300">
              Saved parser template (optional)
              <select
                className={`${inputClass} mt-1`}
                disabled={datasetType === 'CELL_SITE'}
                value={selectedTemplate}
                onChange={(event) => setSelectedTemplate(event.target.value)}
              >
                <option value="">Automatic header alias detection</option>
                {templates.map((template) => (
                  <option key={template.template_id} value={template.template_id}>
                    {template.template_name}{template.operator_name ? ` · ${template.operator_name}` : ''} · {template.timezone_default}
                  </option>
                ))}
              </select>
            </label>
            <button className={primaryButton} disabled={busy || !pickedFile}>
              {busy && <Loader2 className="h-4 w-4 animate-spin" />}
              {busy ? 'Processing…' : 'Upload & normalize'}
            </button>
          </div>
        </form>
      )}

      <div className={cardClass}>
        <div className="mb-4 flex items-center justify-between gap-3">
          <h2 className="font-semibold">Chain-of-Custody Evidence Register ({files.length})</h2>
          <button className={compactSecondaryButton} onClick={() => void reload()}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>
        {files.length === 0 ? <p className="text-sm text-slate-500">No evidence files have been added to this case.</p> : (
          <div className={tableWrapClass}>
            <table className="w-full min-w-[820px] text-left text-sm tabular-nums">
              <thead><tr className={tableHeadRowClass}>
                <th className="px-3 py-2.5">Source file</th><th className="px-3 py-2.5">Type</th>
                <th className="px-3 py-2.5">Quality health</th><th className="px-3 py-2.5">SHA-256 fingerprint</th><th className="px-3 py-2.5">Actions</th>
              </tr></thead>
              <tbody>
                {files.map((file) => {
                  const total = file.total_rows || 0;
                  const valid = file.valid_rows || 0;
                  const dupes = file.duplicate_rows || 0;
                  const errs = file.error_rows || 0;
                  const validPct = total > 0 ? Math.round((valid / total) * 100) : 0;
                  const errPct = total > 0 ? Math.round(((dupes + errs) / total) * 100) : 0;
                  return (
                    <tr key={file.file_id} className={`${tableBodyRowClass} align-top`}>
                      <td className="px-3 py-3 font-medium">
                        {file.original_filename}
                        <div className="mt-0.5 text-xs font-normal text-slate-500">{new Date(file.uploaded_at).toLocaleString()}</div>
                      </td>
                      <td className="px-3 py-3">
                        <span className={`rounded-full px-2.5 py-0.5 font-mono text-[11px] font-semibold ${DATASET_BADGE[file.dataset_type || ''] || 'bg-slate-500/15 text-slate-500'}`}>
                          {file.dataset_type || 'Unclassified'}
                        </span>
                      </td>
                      <td className="px-3 py-3">
                        {file.dataset_type === 'CELL_SITE' ? (
                          <span className="text-xs text-slate-500">Reference tower table</span>
                        ) : (
                          <>
                            <div className="text-xs">
                              <strong>{valid}</strong> / {total || '—'} valid
                              <span className="ml-2 text-slate-500">({dupes} dup · {errs} err)</span>
                            </div>
                            {total > 0 && (
                              <div className="mt-1.5 flex h-1.5 w-36 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                                <div className="bg-emerald-500 transition-all duration-500" style={{ width: `${validPct}%` }} />
                                <div className="bg-amber-500 transition-all duration-500" style={{ width: `${errPct}%` }} />
                              </div>
                            )}
                          </>
                        )}
                      </td>
                      <td className="max-w-[210px] break-all px-3 py-3 font-mono text-[11px] text-slate-500">{file.sha256_hash}</td>
                      <td className="px-3 py-3">
                        <div className="flex flex-wrap gap-2">
                          <button
                            type="button"
                            className={compactSecondaryButton}
                            onClick={() => setViewingFile(file)}
                          >
                            <Eye className="h-3.5 w-3.5" /> View File
                          </button>
                          {file.dataset_type !== 'CELL_SITE' && (
                            <button className={compactSecondaryButton} onClick={() => void loadQuality(file.file_id)}>Quality</button>
                          )}
                          {canInvestigate && file.dataset_type !== 'CELL_SITE' && (
                            <button className={compactSecondaryButton} onClick={() => void openMapping(file.file_id, file.dataset_type)}>Review mapping</button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {quality && (
        <QualityReportModal
          quality={quality}
          file={files.find((item) => item.file_id === quality.file_id)}
          onClose={() => setQuality(null)}
        />
      )}

      {viewingFile && (
        <RawFileViewerModal
          caseId={caseId}
          file={viewingFile}
          onClose={() => setViewingFile(null)}
        />
      )}

      {selectedFile && canInvestigate && (
        <form onSubmit={confirmMapping} className={`${cardClass} space-y-4`}>
          <div>
            <h2 className="font-semibold">Review and confirm column mapping</h2>
            <p className="mt-1 text-xs text-slate-500">Unmapped columns remain in the vault file but are excluded from normalized Parquet fields.</p>
          </div>
          <div className={tableWrapClass}>
            <table className="w-full min-w-[600px] text-left text-sm">
              <thead><tr className={tableHeadRowClass}><th className="px-3 py-2.5">Source column</th><th className="px-3 py-2.5">Canonical field</th><th className="px-3 py-2.5">Match / confidence</th></tr></thead>
              <tbody>
                {mappings.map((mapping, index) => (
                  <tr key={mapping.source_col} className={tableBodyRowClass}>
                    <td className="px-3 py-2.5 font-mono text-xs font-medium">{mapping.source_col}</td>
                    <td className="px-3 py-2.5">
                      <select
                        className={inputClass}
                        value={mapping.canonical_field ?? ''}
                        onChange={(event) => setMappings((current) => current.map((item, itemIndex) => itemIndex === index
                          ? { ...item, canonical_field: event.target.value || null, match_method: 'manual', confidence: event.target.value ? 1 : 0 }
                          : item))}
                      >
                        <option value="">Do not map</option>
                        {canonicalFields.map((field) => <option key={field} value={field}>{field}</option>)}
                      </select>
                    </td>
                    <td className="px-3 py-2.5 text-xs tabular-nums text-slate-500">{mapping.match_method} · {Math.round(mapping.confidence * 100)}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-xs font-medium text-slate-600 dark:text-slate-300">Timestamp timezone override (optional)
              <input className={`${inputClass} mt-1`} value={timezone} placeholder="Template timezone or Asia/Kolkata" onChange={(event) => setTimezone(event.target.value)} />
            </label>
            <label className="text-xs font-medium text-slate-600 dark:text-slate-300">Save mapping template (optional)
              <input className={`${inputClass} mt-1`} value={templateName} maxLength={255} onChange={(event) => setTemplateName(event.target.value)} placeholder="Template name" />
            </label>
          </div>
          <div className="flex gap-2">
            <button className={primaryButton} disabled={busy || mappings.length === 0}>{busy ? 'Saving…' : 'Confirm mapping'}</button>
            <button type="button" className={secondaryButton} onClick={() => { setSelectedFile(''); setMappings([]); }}>Close</button>
          </div>
        </form>
      )}

      <div className={cardClass}>
        <h2 className="font-semibold">Case-Linked Cell-Site References</h2>
        <p className="mt-1 text-xs text-slate-500">
          Coordinates are reference estimates or source-provided values; they do not prove a device’s exact location.
        </p>
        {cellSites?.attribution && <p className="mt-2 text-xs text-slate-600 dark:text-slate-300">{cellSites.attribution}</p>}
        {!cellSites || cellSites.items.length === 0 ? (
          <p className="mt-3 text-sm text-slate-500">No cell-site reference records are linked to evidence in this case.</p>
        ) : (
          <div className={`mt-3 max-h-72 overflow-y-auto ${tableWrapClass}`}>
            <table className="w-full min-w-[650px] text-left text-sm tabular-nums">
              <thead><tr className={tableHeadRowClass}><th className="px-3 py-2.5">Cell ID</th><th className="px-3 py-2.5">Latitude / longitude</th><th className="px-3 py-2.5">Status</th><th className="px-3 py-2.5">Source evidence</th></tr></thead>
              <tbody>
                {cellSites.items.map((site) => (
                  <tr key={site.cell_id_norm} className={tableBodyRowClass}>
                    <td className="px-3 py-2.5 font-mono">{site.cell_id_norm}</td>
                    <td className="px-3 py-2.5">{site.latitude ?? '—'}, {site.longitude ?? '—'}</td>
                    <td className="px-3 py-2.5">{site.verification_status}</td>
                    <td className="px-3 py-2.5 font-mono text-xs">{site.source_evidence_file_id || '—'}<div className="text-slate-500">{site.source_provenance}</div></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {cellSites.total > cellSites.items.length && <p className="px-3 py-2 text-xs text-slate-500">Showing {cellSites.items.length} of {cellSites.total} references.</p>}
          </div>
        )}
      </div>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className={subCardClass}>
      <div className="font-mono text-[10px] uppercase tracking-wider text-slate-500">{label}</div>
      <div className="mt-1 text-xl font-bold tabular-nums">{value}</div>
    </div>
  );
}

function AnalyticsPanel({
  caseId,
  view,
  onChangeView,
  initialSubscriber = '',
}: {
  caseId: string;
  view: AnalyticsView;
  onChangeView: (view: AnalyticsView, nextSubscriber?: string) => void;
  initialSubscriber?: string;
}) {
  const [summary, setSummary] = useState<AnalyticsSummary | null>(null);
  const [suggestions, setSuggestions] = useState<TopEntitiesResult>({ subscribers: [], cells: [] });
  const [subscriber, setSubscriber] = useState(initialSubscriber);
  const [cellId, setCellId] = useState('');
  const [startTime, setStartTime] = useState('');
  const [endTime, setEndTime] = useState('');
  const [timeline, setTimeline] = useState<TimelineResult | null>(null);
  const [contacts, setContacts] = useState<TopContactsResult | null>(null);
  const [destinations, setDestinations] = useState<TopIPDRDestinationsResult | null>(null);
  const [tower, setTower] = useState<TowerObservationsResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (initialSubscriber) setSubscriber(initialSubscriber);
  }, [initialSubscriber]);

  useEffect(() => {
    apiClient.get<AnalyticsSummary>(`/cases/${caseId}/analytics/summary`)
      .then(({ data }) => setSummary(data))
      .catch((requestError: unknown) => setError(errorMessage(requestError)));
    apiClient.get<TopEntitiesResult>(`/cases/${caseId}/analytics/top-entities`)
      .then(({ data }) => setSuggestions(data))
      .catch((requestError: unknown) => setError(errorMessage(requestError)));
  }, [caseId]);

  function clearResults() {
    setTimeline(null);
    setContacts(null);
    setDestinations(null);
    setTower(null);
  }

  async function runAnalysis(event: FormEvent) {
    event.preventDefault();
    setLoading(true);
    setError('');
    clearResults();
    try {
      const params = buildTimeRangeParams(startTime, endTime);
      if (view === 'timeline' || view === 'cdr' || view === 'ipdr') {
        if (!subscriber.trim()) {
          throw new Error('Enter a subscriber identifier for this analysis.');
        }
        params.subscriber_id = subscriber.trim();
      }
      if (view === 'timeline') {
        const { data } = await apiClient.get<TimelineResult>(`/cases/${caseId}/analytics/timeline`, {
          params: { ...params, limit: 1000 },
        });
        setTimeline(data);
      } else if (view === 'cdr') {
        const { data } = await apiClient.get<TopContactsResult>(`/cases/${caseId}/analytics/cdr/top-contacts`, {
          params: { ...params, limit: 100 },
        });
        setContacts(data);
      } else if (view === 'ipdr') {
        const { data } = await apiClient.get<TopIPDRDestinationsResult>(`/cases/${caseId}/analytics/ipdr/destinations`, {
          params: { ...params, limit: 100 },
        });
        setDestinations(data);
      } else if (view === 'tower') {
        if (!subscriber.trim() && !cellId.trim()) {
          throw new Error('Enter a subscriber identifier or cell ID for tower analysis.');
        }
        if (subscriber.trim()) params.subscriber_id = subscriber.trim();
        if (cellId.trim()) params.cell_id = cellId.trim();
        const { data } = await apiClient.get<TowerObservationsResult>(`/cases/${caseId}/analytics/tower/observations`, {
          params: { ...params, limit: 500 },
        });
        setTower(data);
      }
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  const visualTabs = [
    ['summary', 'Case summary', <Database key="s" className="h-3.5 w-3.5" />],
    ['suspect', 'Suspect 360°', <UserCheck key="su" className="h-3.5 w-3.5" />],
    ['charts', 'Charts & patterns', <Activity key="ch" className="h-3.5 w-3.5" />],
    ['graph', 'Link graph', <Network key="g" className="h-3.5 w-3.5" />],
    ['map', 'Tower map', <MapPin key="m" className="h-3.5 w-3.5" />],
    ['compare', 'Compare numbers', <GitCompareArrows key="co" className="h-3.5 w-3.5" />],
    ['imei', 'Shadow / IMEI tracker', <Smartphone key="imei-tab" className="h-3.5 w-3.5" />],
  ] as const;

  const forensicTabs = [
    ['timeline', 'Unified timeline', <Clock key="tl" className="h-3.5 w-3.5" />],
    ['cdr', 'CDR contacts', <Phone key="cd" className="h-3.5 w-3.5" />],
    ['ipdr', 'IPDR endpoints', <Globe key="ip" className="h-3.5 w-3.5" />],
    ['tower', 'Tower observations', <Radio key="tw" className="h-3.5 w-3.5" />],
  ] as const;

  return (
    <div className="space-y-5">
      {error && <Message>{error}</Message>}
      <div role="tablist" aria-label="Analytical views" className={`${cardClass} grid gap-3 md:grid-cols-2 p-3.5`}>
        <div>
          <div className="mb-1.5 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-400">
            Visual Intelligence
          </div>
          <div className="flex flex-wrap gap-1.5">
            {visualTabs.map(([key, label, icon]) => (
              <button
                key={key}
                role="tab"
                aria-selected={view === key}
                className={
                  view === key
                    ? 'inline-flex items-center gap-1.5 rounded-md bg-gradient-to-r from-cyan-600 to-sky-600 px-2.5 py-1.5 text-xs font-semibold text-white shadow-sm'
                    : compactSecondaryButton
                }
                onClick={() => { onChangeView(key); setError(''); clearResults(); }}
              >
                {icon}
                {label}
              </button>
            ))}
          </div>
        </div>
        <div>
          <div className="mb-1.5 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-400">
            Raw Record Forensics
          </div>
          <div className="flex flex-wrap gap-1.5">
            {forensicTabs.map(([key, label, icon]) => (
              <button
                key={key}
                role="tab"
                aria-selected={view === key}
                className={
                  view === key
                    ? 'inline-flex items-center gap-1.5 rounded-md bg-gradient-to-r from-cyan-600 to-sky-600 px-2.5 py-1.5 text-xs font-semibold text-white shadow-sm'
                    : compactSecondaryButton
                }
                onClick={() => { onChangeView(key); setError(''); clearResults(); }}
              >
                {icon}
                {label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {view === 'imei' ? (
        <ImeiTrackerPanel caseId={caseId} />
      ) : view === 'suspect' ? (
        <SuspectProfilePanel
          caseId={caseId}
          initialSubscriber={subscriber}
          initialStartTime={startTime}
          initialEndTime={endTime}
          onOpenView={(nextView, sub) => {
            setSubscriber(sub);
            onChangeView(nextView, sub);
          }}
        />
      ) : view === 'charts' ? (
        <AnalyticsCharts
          caseId={caseId}
          initialSubscriber={subscriber}
          initialStartTime={startTime}
          initialEndTime={endTime}
          onTimeRangeChange={(nextStart, nextEnd) => {
            setStartTime(nextStart);
            setEndTime(nextEnd);
          }}
          onInspectSubscriber={(sub) => {
            setSubscriber(sub);
            onChangeView('suspect', sub);
          }}
        />
      ) : view === 'graph' ? (
        <NetworkGraphPanel
          caseId={caseId}
          initialSubscriber={subscriber}
          initialStartTime={startTime}
          initialEndTime={endTime}
          onTimeRangeChange={(nextStart, nextEnd) => {
            setStartTime(nextStart);
            setEndTime(nextEnd);
          }}
        />
      ) : view === 'map' ? (
        <CellSiteMapPanel caseId={caseId} initialSubscriber={subscriber} />
      ) : view === 'compare' ? (
        <CompareSubscribersPanel caseId={caseId} />
      ) : view === 'summary' ? (
        <div className={cardClass}>
          <h2 className="font-semibold">Evidence Quality Overview</h2>
          {!summary ? <p className="mt-3 text-sm text-slate-500">Loading summary…</p> : (
            <>
              <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
                <Metric label="Evidence files" value={summary.evidence_files} />
                {Object.entries(summary.quality_totals).map(([key, value]) => <Metric key={key} label={key.replaceAll('_', ' ')} value={value} />)}
              </div>
              <div className="mt-5 grid gap-3 md:grid-cols-3">
                {Object.entries(summary.datasets).map(([dataset, values]) => (
                  <div key={dataset} className={subCardClass}>
                    <span className={`inline-block rounded-full px-2.5 py-0.5 font-mono text-xs font-semibold ${DATASET_BADGE[dataset] || 'bg-slate-500/15'}`}>
                      {dataset}
                    </span>
                    <p className="mt-2 text-sm tabular-nums text-slate-600 dark:text-slate-300">
                      {values.files} files · {values.rows} rows · <strong>{values.valid_rows} valid</strong> · {values.duplicate_rows} duplicates · {values.error_rows} errors
                    </p>
                  </div>
                ))}
              </div>
              <ul className="mt-4 list-disc space-y-1 pl-5 text-xs text-slate-500">{summary.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
            </>
          )}
        </div>
      ) : (
        <form onSubmit={runAnalysis} className={`${cardClass} space-y-3`}>
          <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-4">
            <label className="text-xs font-medium text-slate-600 dark:text-slate-300">Subscriber identifier {view === 'tower' ? '(optional if cell ID supplied)' : ''}
              <input className={`${inputClass} mt-1 font-mono`} required={view !== 'tower'} maxLength={50} placeholder="Subscriber identifier" value={subscriber} onChange={(event) => { setSubscriber(event.target.value); clearResults(); }} />
            </label>
            {view === 'tower' && (
              <label className="text-xs font-medium text-slate-600 dark:text-slate-300">Cell ID (optional)
                <input className={`${inputClass} mt-1 font-mono`} maxLength={100} placeholder="Cell identifier" value={cellId} onChange={(event) => { setCellId(event.target.value); clearResults(); }} />
              </label>
            )}
            <TimeRangeInputs
              startTime={startTime}
              endTime={endTime}
              onStartChange={(val) => {
                setStartTime(val);
                clearResults();
              }}
              onEndChange={(val) => {
                setEndTime(val);
                clearResults();
              }}
            />
            <button className={`${primaryButton} self-end`} disabled={loading}>
              {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
              {loading ? 'Searching…' : 'Run analysis'}
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-200/70 pt-2.5 text-xs dark:border-slate-800">
            <span className="text-slate-500">Quick fill:</span>
            {suggestions.subscribers.map((item) => (
              <button
                key={item}
                type="button"
                className={compactSecondaryButton}
                onClick={() => { setSubscriber(item); clearResults(); }}
              >
                {item}
              </button>
            ))}
            {view === 'tower' && (
              suggestions.cells.map((item) => (
                <button key={item} type="button" className={compactSecondaryButton} onClick={() => { setCellId(item); clearResults(); }}>
                  {item}
                </button>
              ))
            )}
          </div>
        </form>
      )}
      {timeline && (
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Unified timeline — {timeline.total_matching} matching records</h2>
            <button className={compactSecondaryButton} onClick={() => exportCsv(
              `timeline-${caseId}.csv`,
              ['timestamp_utc', 'dataset_type', 'subscriber_id', 'counterparty', 'cell_ids', 'event_type', 'details', 'validation_flags', 'source_ref'],
              timeline.events.map((item) => [item.timestamp_utc, item.dataset_type, item.subscriber_id, item.counterparty, item.cell_ids, item.event_type, item.details, item.validation_flags, item.source_ref]),
            )}><Download className="h-3.5 w-3.5" /> Export displayed rows (CSV)</button>
          </div>
          {timeline.total_matching > timeline.events.length && <p className="mb-2 text-xs text-amber-600 dark:text-amber-400">Showing first {timeline.events.length} of {timeline.total_matching}; narrow the time range to inspect further.</p>}
          {timeline.events.length === 0 && <p className="py-4 text-sm text-slate-500">No matching records were found.</p>}
          <div className={tableWrapClass}>
            <table className="w-full min-w-[900px] text-left text-sm tabular-nums">
              <thead><tr className={tableHeadRowClass}><th className="px-3 py-2.5">Time (UTC)</th><th className="px-3 py-2.5">Dataset</th><th className="px-3 py-2.5">Counterparty</th><th className="px-3 py-2.5">Cell IDs</th><th className="px-3 py-2.5">Event</th><th className="px-3 py-2.5">Source row</th><th className="px-3 py-2.5">Flags</th></tr></thead>
              <tbody>{timeline.events.map((item, index) => (
                <tr key={`${item.source_ref.file_id}-${item.source_ref.source_row_num}-${index}`} className={tableBodyRowClass}>
                  <td className="px-3 py-2">{item.timestamp_utc || 'Invalid timestamp'}</td>
                  <td className="px-3 py-2"><span className={`rounded-full px-2 py-0.5 font-mono text-xs font-semibold ${DATASET_BADGE[item.dataset_type] || ''}`}>{item.dataset_type}</span></td>
                  <td className="px-3 py-2 font-mono">{item.counterparty || '—'}</td><td className="px-3 py-2 font-mono text-xs">{item.cell_ids.join(', ') || '—'}</td>
                  <td className="px-3 py-2">{item.event_type}</td><td className="px-3 py-2"><EvidenceRowInspector caseId={caseId} fileId={item.source_ref.file_id} rowNum={item.source_ref.source_row_num} /></td>
                  <td className="px-3 py-2 text-xs">{item.validation_flags.join(', ') || '—'}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          <Limitations items={timeline.limitations} />
        </div>
      )}
      {contacts && (
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Top CDR contacts — <span className="font-mono">{contacts.subscriber_id}</span></h2>
            <button className={compactSecondaryButton} onClick={() => exportCsv(
              `cdr-contacts-${caseId}.csv`,
              ['contact', 'record_count', 'total_duration_sec', 'first_seen_utc', 'last_seen_utc', 'source_ref_count', 'source_refs'],
              contacts.contacts.map((item) => [item.contact, item.record_count, item.total_duration_sec, item.first_seen_utc, item.last_seen_utc, item.source_ref_count, item.source_refs]),
            )}><Download className="h-3.5 w-3.5" /> Export displayed rows (CSV)</button>
          </div>
          <p className="mb-3 text-xs text-slate-500">Duplicate rows excluded: {contacts.duplicates_excluded}. Top {contacts.contacts.length} contacts shown.</p>
          <div className={tableWrapClass}>
            <table className="w-full min-w-[800px] text-left text-sm tabular-nums">
              <thead><tr className={tableHeadRowClass}><th className="px-3 py-2.5">Contact</th><th className="px-3 py-2.5">Records</th><th className="px-3 py-2.5">Duration (sec)</th><th className="px-3 py-2.5">First seen (UTC)</th><th className="px-3 py-2.5">Last seen (UTC)</th><th className="px-3 py-2.5">Source refs</th></tr></thead>
              <tbody>{contacts.contacts.map((item) => (
                <tr key={item.contact} className={tableBodyRowClass}>
                  <td className="px-3 py-2.5 font-mono font-semibold">{item.contact}</td><td className="px-3 py-2.5">{item.record_count}</td><td className="px-3 py-2.5">{item.total_duration_sec}</td>
                  <td className="px-3 py-2.5">{item.first_seen_utc || '—'}</td><td className="px-3 py-2.5">{item.last_seen_utc || '—'}</td>
                  <td className="px-3 py-2.5"><details><summary className="cursor-pointer text-cyan-600 dark:text-cyan-400">{item.source_ref_count} source rows</summary><div className="mt-2 space-y-2">{item.source_refs.map((ref, index) => <div key={`${ref.file_id}-${ref.source_row_num}-${index}`} className="rounded border border-slate-200 p-2 dark:border-slate-700"><span className="mb-1 block font-mono text-[11px]">File {ref.file_id?.slice(0, 12) ?? '—'} • Row #{ref.source_row_num ?? '—'}</span><EvidenceRowInspector caseId={caseId} fileId={ref.file_id} rowNum={ref.source_row_num} /></div>)}</div></details></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {contacts.contacts.length === 0 && <p className="py-4 text-sm text-slate-500">No matching contacts were found.</p>}
          <Limitations items={contacts.limitations} />
        </div>
      )}
      {destinations && (
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">IPDR destinations — <span className="font-mono">{destinations.subscriber_id}</span></h2>
            <button className={compactSecondaryButton} onClick={() => exportCsv(
              `ipdr-destinations-${caseId}.csv`,
              ['destination_ip', 'destination_port', 'protocol', 'session_count', 'total_bytes', 'source_ref_count', 'source_refs'],
              destinations.destinations.map((item) => [item.destination_ip, item.destination_port, item.protocol, item.session_count, item.total_bytes, item.source_ref_count, item.source_refs]),
            )}><Download className="h-3.5 w-3.5" /> Export displayed rows (CSV)</button>
          </div>
          <p className="mb-3 text-xs text-slate-500">Duplicates excluded: {destinations.duplicates_excluded} · invalid destinations excluded: {destinations.invalid_destination_rows}.</p>
          <div className={tableWrapClass}>
            <table className="w-full min-w-[750px] text-left text-sm tabular-nums">
              <thead><tr className={tableHeadRowClass}><th className="px-3 py-2.5">Destination IP</th><th className="px-3 py-2.5">Port</th><th className="px-3 py-2.5">Protocol</th><th className="px-3 py-2.5">Sessions</th><th className="px-3 py-2.5">Bytes</th><th className="px-3 py-2.5">Source refs</th></tr></thead>
              <tbody>{destinations.destinations.map((item, index) => (
                <tr key={`${item.destination_ip}-${item.destination_port}-${item.protocol}-${index}`} className={tableBodyRowClass}>
                  <td className="px-3 py-2.5 font-mono font-semibold">{item.destination_ip}</td><td className="px-3 py-2.5">{item.destination_port ?? '—'}</td>
                  <td className="px-3 py-2.5">{item.protocol || '—'}</td><td className="px-3 py-2.5">{item.session_count}</td><td className="px-3 py-2.5">{item.total_bytes}</td>
                  <td className="px-3 py-2.5"><details><summary className="cursor-pointer text-cyan-600 dark:text-cyan-400">{item.source_ref_count} source rows</summary><div className="mt-2 space-y-2">{item.source_refs.map((ref, refIndex) => <div key={`${ref.file_id}-${ref.source_row_num}-${refIndex}`} className="rounded border border-slate-200 p-2 dark:border-slate-700"><span className="mb-1 block font-mono text-[11px]">File {ref.file_id?.slice(0, 12) ?? '—'} • Row #{ref.source_row_num ?? '—'}</span><EvidenceRowInspector caseId={caseId} fileId={ref.file_id} rowNum={ref.source_row_num} /></div>)}</div></details></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {destinations.destinations.length === 0 && <p className="py-4 text-sm text-slate-500">No matching IPDR destinations were found.</p>}
          <Limitations items={destinations.limitations} />
        </div>
      )}
      {tower && (
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Tower observations — {tower.total_matching} records</h2>
            <button className={compactSecondaryButton} onClick={() => exportCsv(
              `tower-observations-${caseId}.csv`,
              ['timestamp_utc', 'subscriber_id', 'cell_id', 'event_type', 'sector', 'validation_flags', 'interpretation', 'source_ref'],
              tower.observations.map((item) => [item.timestamp_utc, item.subscriber_id, item.cell_id, item.event_type, item.sector, item.validation_flags, item.interpretation, item.source_ref]),
            )}><Download className="h-3.5 w-3.5" /> Export displayed rows (CSV)</button>
          </div>
          {tower.total_matching > tower.observations.length && <p className="mb-2 text-xs text-amber-600 dark:text-amber-400">Showing first {tower.observations.length} of {tower.total_matching}; narrow the time range.</p>}
          <div className={tableWrapClass}>
            <table className="w-full min-w-[800px] text-left text-sm tabular-nums">
              <thead><tr className={tableHeadRowClass}><th className="px-3 py-2.5">Time (UTC)</th><th className="px-3 py-2.5">Subscriber</th><th className="px-3 py-2.5">Cell ID</th><th className="px-3 py-2.5">Event</th><th className="px-3 py-2.5">Sector</th><th className="px-3 py-2.5">Source row</th><th className="px-3 py-2.5">Flags</th><th className="px-3 py-2.5">Interpretation</th></tr></thead>
              <tbody>{tower.observations.map((item, index) => (
                <tr key={`${item.source_ref.file_id}-${item.source_ref.source_row_num}-${index}`} className={tableBodyRowClass}>
                  <td className="px-3 py-2">{item.timestamp_utc || 'Invalid timestamp'}</td><td className="px-3 py-2 font-mono">{item.subscriber_id || '—'}</td>
                  <td className="px-3 py-2 font-mono">{item.cell_id || '—'}</td><td className="px-3 py-2">{item.event_type || '—'}</td><td className="px-3 py-2">{item.sector || '—'}</td>
                  <td className="px-3 py-2"><EvidenceRowInspector caseId={caseId} fileId={item.source_ref.file_id} rowNum={item.source_ref.source_row_num} /></td><td className="px-3 py-2 text-xs">{item.validation_flags.join(', ') || '—'}</td>
                  <td className="px-3 py-2 text-xs text-slate-500">{item.interpretation}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {tower.observations.length === 0 && <p className="py-4 text-sm text-slate-500">No matching tower observations were found.</p>}
        </div>
      )}
      {view === 'tower' && <TowerCommonDumpsPanel caseId={caseId} />}
    </div>
  );
}

function Limitations({ items }: { items: string[] }) {
  return (
    <ul className="mt-4 list-disc space-y-1 pl-5 text-xs text-slate-500">
      {items.map((item) => <li key={item}>{item}</li>)}
    </ul>
  );
}

function FindingsPanel({ caseId, canReview }: { caseId: string; canReview: boolean }) {
  const [page, setPage] = useState<FindingsPage | null>(null);
  const [windowSeconds, setWindowSeconds] = useState(300);
  const [ruleFilter, setRuleFilter] = useState('ALL');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function reload(nextRule = ruleFilter, nextStatus = statusFilter) {
    try {
      const params: Record<string, string | number> = { page: 1, page_size: 100 };
      if (nextRule !== 'ALL') params.rule_code = nextRule;
      if (nextStatus !== 'ALL') params.analyst_status = nextStatus;
      const { data } = await apiClient.get<FindingsPage>(`/cases/${caseId}/analytics/findings`, { params });
      setPage(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  useEffect(() => { void reload(ruleFilter, statusFilter); }, [caseId, ruleFilter, statusFilter]);

  async function runCorrelations() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { data } = await apiClient.post(`/cases/${caseId}/analytics/correlations/run`, { window_seconds: windowSeconds });
      setNotice(`Processed ${data.processed_records} records. Added ${data.inserted_count} new leads; ${data.existing_count} already existed.`);
      await reload();
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function review(findingId: string, status: string) {
    const note = window.prompt('Optional analyst note. Do not treat this automated lead as proof.');
    if (note === null) return;
    setError('');
    try {
      await apiClient.patch(`/cases/${caseId}/analytics/findings/${findingId}`, {
        analyst_status: status,
        analyst_note: note.trim() || null,
      });
      await reload();
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  const items = page?.items ?? [];
  const rules = useMemo(() => {
    const defaults = [
      'IMPOSSIBLE_TRAVEL',
      'SIM_SWAP_CANDIDATE',
      'CDR_TOWER_SYNC',
      'CDR_IPDR_BURST',
      'CO_LOCATION',
      'COMMON_CONTACT_BRIDGE',
    ];
    return Array.from(new Set([...defaults, ...items.map((i) => i.rule_code)]));
  }, [items]);
  const filtered = items;

  return (
    <div className="space-y-5">
      {error && <Message>{error}</Message>}
      {notice && <Message kind="info">{notice}</Message>}
      {canReview && (
        <div className={`${cardClass} ${busy ? 'tt-scan-line' : ''} flex flex-wrap items-end gap-3`}>
          <label className="text-xs font-medium text-slate-600 dark:text-slate-300">Correlation window (seconds)
            <input className={`${inputClass} mt-1 w-44 tabular-nums`} type="number" min={1} max={1800} value={windowSeconds} onChange={(event) => setWindowSeconds(Number(event.target.value))} />
          </label>
          <button className={primaryButton} onClick={() => void runCorrelations()} disabled={busy}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <GitCompare className="h-4 w-4" />}
            {busy ? 'Analyzing…' : 'Run bounded correlation'}
          </button>
          <p className="basis-full text-xs text-slate-500">Deterministic leads only — every match links to source file rows and requires human verification.</p>
        </div>
      )}

      <div className={`${cardClass} space-y-4`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold">Triage Board ({filtered.length} / {page?.total ?? 0})</h2>
          <button className={compactSecondaryButton} onClick={() => void reload()}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>

        {((page?.total ?? 0) > 0 || ruleFilter !== 'ALL' || statusFilter !== 'ALL') && (
          <div className="flex flex-wrap items-center gap-3 border-y border-slate-200/70 py-3 text-xs dark:border-slate-800">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-mono text-[10px] uppercase text-slate-500">Rule:</span>
              {['ALL', ...rules].map((r) => (
                <button
                  key={r}
                  type="button"
                  onClick={() => setRuleFilter(r)}
                  className={ruleFilter === r ? 'rounded bg-cyan-600 px-2 py-1 font-semibold text-white' : compactSecondaryButton}
                >
                  {r}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-mono text-[10px] uppercase text-slate-500">Status:</span>
              {['ALL', 'UNVERIFIED', 'RELEVANT', 'REQUIRES_VERIFICATION', 'NOT_RELEVANT'].map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => setStatusFilter(s)}
                  className={statusFilter === s ? 'rounded bg-cyan-600 px-2 py-1 font-semibold text-white' : compactSecondaryButton}
                >
                  {s.replaceAll('_', ' ')}
                </button>
              ))}
            </div>
          </div>
        )}

        {!page || filtered.length === 0 ? (
          <p className="text-sm text-slate-500">No correlation leads match the current filters.</p>
        ) : (
          <div className="space-y-3">
            {filtered.map((finding) => (
              <FindingCard key={finding.finding_id} caseId={caseId} finding={finding} canReview={canReview} onReview={review} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function FindingCard({
  caseId,
  finding,
  canReview,
  onReview,
}: {
  caseId: string;
  finding: CorrelationFinding;
  canReview: boolean;
  onReview: (id: string, status: string) => Promise<void>;
}) {
  const rawEvidence = finding.source_refs_json?.evidence;
  const sourceRefs = Array.isArray(rawEvidence)
    ? rawEvidence.filter((item): item is { file_id: string; source_row_num: number } =>
        Boolean(
          item
          && typeof item === 'object'
          && 'file_id' in item
          && typeof item.file_id === 'string'
          && 'source_row_num' in item
          && typeof item.source_row_num === 'number',
        ))
    : [];
  return (
    <article className={subCardClass}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`rounded px-2 py-0.5 font-mono text-[11px] font-bold ${
                finding.rule_code === 'IMPOSSIBLE_TRAVEL'
                  ? 'bg-rose-500/15 text-rose-600 dark:text-rose-300'
                  : 'bg-cyan-500/15 text-cyan-700 dark:text-cyan-300'
              }`}
            >
              {finding.rule_code}
            </span>
            {finding.time_delta_sec !== null && (
              <span className="font-mono text-xs text-slate-500">Δ {finding.time_delta_sec}s</span>
            )}
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-2 font-mono text-sm font-semibold">
            <span>{finding.primary_entity || '—'}</span>
            <ArrowRight className="h-3.5 w-3.5 text-cyan-500" />
            <span>{finding.secondary_entity || '—'}</span>
          </div>
          <p className="mt-1 text-xs text-slate-500">{finding.rule_description || finding.confidence_note}</p>
        </div>
        <span className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold ${FINDING_BADGE[finding.analyst_status] || FINDING_BADGE.UNVERIFIED}`}>
          {finding.analyst_status.replaceAll('_', ' ')}
        </span>
      </div>
      {finding.analyst_note && (
        <p className="mt-2 rounded bg-slate-200/60 px-2.5 py-1.5 text-xs dark:bg-slate-900">
          <strong>Analyst note:</strong> {finding.analyst_note}
        </p>
      )}
      <details className="mt-3 text-xs">
        <summary className="cursor-pointer font-medium text-cyan-600 dark:text-cyan-400">Source references &amp; forensic caveat</summary>
        <p className="my-2 text-slate-600 dark:text-slate-300">{finding.confidence_note}</p>
        <div className="flex flex-wrap gap-2">
          {sourceRefs.map((ref, index) => (
            <div key={`${ref.file_id}-${ref.source_row_num}-${index}`} className="rounded-lg border border-slate-200 bg-slate-50 p-2 dark:border-slate-700 dark:bg-slate-950">
              <span className="mb-1 block font-mono text-[11px] text-slate-600 dark:text-slate-300">
                File {ref.file_id.slice(0, 12)} • Row #{ref.source_row_num}
              </span>
              <EvidenceRowInspector caseId={caseId} fileId={ref.file_id} rowNum={ref.source_row_num} />
            </div>
          ))}
          {sourceRefs.length === 0 && <span className="text-slate-500">No source rows recorded.</span>}
        </div>
      </details>
      {canReview && (
        <div className="mt-3 flex flex-wrap gap-2">
          {['RELEVANT', 'REQUIRES_VERIFICATION', 'NOT_RELEVANT'].map((status) => (
            <button key={status} className={compactSecondaryButton} onClick={() => void onReview(finding.finding_id, status)}>{status.replaceAll('_', ' ')}</button>
          ))}
        </div>
      )}
    </article>
  );
}

function ReportsPanel({ caseId, canGenerate }: { caseId: string; canGenerate: boolean }) {
  const [reports, setReports] = useState<ReportRecord[]>([]);
  const [reportType, setReportType] = useState<'PDF' | 'XLSX'>('PDF');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [signatureResult, setSignatureResult] = useState<ReportSignatureVerification | null>(null);

  async function reload() {
    try {
      const { data } = await apiClient.get<ReportRecord[]>(`/cases/${caseId}/reports`);
      setReports(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  useEffect(() => { void reload(); }, [caseId]);

  async function generate() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { data } = await apiClient.post<ReportRecord & { download_url: string }>(`/cases/${caseId}/reports`, { report_type: reportType });
      setNotice(`Report generated with SHA-256 ${data.report_sha256}.`);
      await reload();
      await download(data.report_id, data.report_type);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function download(reportId: string, type: string) {
    setError('');
    try {
      const { data } = await apiClient.get<Blob>(`/cases/${caseId}/reports/${reportId}/download`, { responseType: 'blob' });
      const objectUrl = URL.createObjectURL(data);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = `trace-tel-${caseId}-${reportId}.${type.toLowerCase()}`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  async function verifySignature(reportId: string) {
    setError('');
    setSignatureResult(null);
    try {
      const { data } = await apiClient.get<ReportSignatureVerification>(
        `/cases/${caseId}/reports/${reportId}/verify-signature`,
      );
      setSignatureResult(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  async function downloadSignature(reportId: string) {
    setError('');
    try {
      const { data } = await apiClient.get<Blob>(
        `/cases/${caseId}/reports/${reportId}/signature`,
        { responseType: 'blob' },
      );
      const objectUrl = URL.createObjectURL(data);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = `trace-tel-${reportId}.sig.json`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  return (
    <div className="space-y-5">
      {error && <Message>{error}</Message>}
      {notice && <Message kind="info">{notice}</Message>}
      {canGenerate && (
        <div className={`${cardClass} space-y-4`}>
          <h2 className="font-semibold">Generate Integrity-Verified Case Dossier</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            {(
              [
                ['PDF', 'PDF Forensic Dossier', 'Formatted case brief with evidence SHA-256 hashes, findings, and limitations.'],
                ['XLSX', 'Excel Analytical Workbook', 'Multi-sheet spreadsheet export protected against formula injection.'],
              ] as const
            ).map(([fmt, title, desc]) => (
              <button
                key={fmt}
                type="button"
                onClick={() => setReportType(fmt)}
                className={`rounded-xl border p-4 text-left transition ${
                  reportType === fmt
                    ? 'border-cyan-500 bg-cyan-500/10 ring-1 ring-cyan-500/40'
                    : 'border-slate-200 hover:border-slate-300 dark:border-slate-800 dark:hover:border-slate-700'
                }`}
              >
                <div className="font-semibold">{title}</div>
                <div className="mt-1 text-xs text-slate-500">{desc}</div>
              </button>
            ))}
          </div>
          <button className={primaryButton} onClick={() => void generate()} disabled={busy}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileCheck2 className="h-4 w-4" />}
            {busy ? 'Building report…' : `Generate ${reportType} report`}
          </button>
        </div>
      )}
      <div className={cardClass}>
        <h2 className="mb-3 font-semibold">Sealed Report Artifacts ({reports.length})</h2>
        {reports.length === 0 ? <p className="text-sm text-slate-500">No reports have been generated.</p> : (
          <div className="space-y-3">
            {reports.map((report) => (
              <article key={report.report_id} className={`${subCardClass} flex flex-wrap items-center justify-between gap-3`}>
                <div>
                  <p className="font-medium">
                    <span className="mr-2 rounded bg-cyan-500/15 px-2 py-0.5 font-mono text-xs font-semibold text-cyan-700 dark:text-cyan-300">{report.report_type}</span>
                    {new Date(report.generated_at).toLocaleString()}
                  </p>
                  <p className="mt-1 break-all font-mono text-xs text-slate-500">{report.report_sha256 || 'No artifact hash available'}</p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button className={compactSecondaryButton} disabled={!report.report_sha256} onClick={() => void download(report.report_id, report.report_type)}>
                    <Download className="h-3.5 w-3.5" /> Download
                  </button>
                  <button className={compactSecondaryButton} disabled={!report.has_digital_signature} onClick={() => void verifySignature(report.report_id)}>
                    <ShieldCheck className="h-3.5 w-3.5" /> Verify signature
                  </button>
                  <button className={compactSecondaryButton} disabled={!report.has_artifact_signature} onClick={() => void downloadSignature(report.report_id)}>
                    <Download className="h-3.5 w-3.5" /> .sig.json
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}
        {signatureResult && (
          <div className={`mt-3 rounded-lg border p-3 text-xs ${signatureResult.verified ? infoAlertClass : dangerAlertClass}`}>
            <p className="font-semibold">{signatureResult.verified ? 'Ed25519 signature verified' : 'Signature verification failed'}</p>
            <p className="mt-1 break-all">Key fingerprint: {signatureResult.key_fingerprint_sha256 || 'Unavailable'}</p>
            <p className="break-all">Artifact SHA-256: {signatureResult.report_sha256}</p>
          </div>
        )}
      </div>
    </div>
  );
}

export default function App() {
  const navigate = useNavigate();
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [checkingSession, setCheckingSession] = useState(true);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [darkMode, setDarkMode] = useState(() => localStorage.getItem('trace-tel-theme') !== 'light');

  useEffect(() => {
    document.documentElement.classList.toggle('dark', darkMode);
    localStorage.setItem('trace-tel-theme', darkMode ? 'dark' : 'light');
  }, [darkMode]);

  useEffect(() => {
    let active = true;
    apiClient.get<UserProfile>('/users/me')
      .then(({ data }) => { if (active) setProfile(data); })
      .catch(() => { if (active) setProfile(null); })
      .finally(() => { if (active) setCheckingSession(false); });
    return () => { active = false; };
  }, []);

  async function logout() {
    try {
      await apiClient.post('/auth/logout');
    } finally {
      setProfile(null);
      navigate('/', { replace: true });
    }
  }

  if (checkingSession) return <div className="tt-auth-bg flex min-h-screen items-center justify-center text-sm text-slate-300" role="status">Checking secure session…</div>;
  if (!profile) {
    return (
      <Routes>
        <Route path="*" element={<LoginPage onLogin={setProfile} />} />
      </Routes>
    );
  }

  return (
    <div className="tt-shell-bg flex min-h-screen">
      <SidebarNav
        profile={profile}
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
      />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopCommandBar
          profile={profile}
          darkMode={darkMode}
          onToggleTheme={() => setDarkMode((value) => !value)}
          onLogout={() => void logout()}
          onOpenMenu={() => setSidebarOpen(true)}
        />
        <main className="flex-1">
          <Routes>
            <Route path="/cases" element={<CaseListPage profile={profile} />} />
            <Route path="/cases/:caseId" element={<CaseDetailPage profile={profile} />} />
            <Route path="/audit" element={<AuditLogPage />} />
            <Route path="/" element={<Navigate to="/cases" replace />} />
            <Route path="*" element={<Navigate to="/cases" replace />} />
          </Routes>
        </main>
        <footer className="border-t border-slate-200/80 bg-white/70 px-4 py-3 text-center text-xs text-slate-500 backdrop-blur dark:border-slate-800/80 dark:bg-[#050b16]/70">
          TRACE-TEL Enterprise Forensic Suite · Analytical output is decision support; verify against original evidence.
        </footer>
      </div>
    </div>
  );
}
