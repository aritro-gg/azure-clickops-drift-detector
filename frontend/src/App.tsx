import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  InteractionRequiredAuthError,
  type AuthenticationResult,
} from '@azure/msal-browser';
import { useMsal } from '@azure/msal-react';

interface DiffRow {
  expected: string | null;
  actual: string | null;
  expected_change: string;
  actual_change: string;
  expected_number: number | null;
  actual_number: number | null;
}

interface AffectedResource {
  id: string;
  name: string;
  label: string;
  relationship: string;
}

interface DriftEvent {
  event_id: string;
  resource_id: string;
  resource_type: string | null;
  display_resource_type: string;
  operation: string | null;
  event_type: string;
  actor: string | null;
  display_actor: string;
  actor_id: string | null;
  actor_classification: string;
  caller_ip: string | null;
  event_time: string | null;
  received_at: string;
  drift_state: string;
  display_drift_state: string;
  expected: unknown;
  actual: unknown;
  comparison_rows: DiffRow[];
  affected_resources: AffectedResource[];
  impact_analysis_status: string;
  billing_note: string | null;
  severity: string;
  status: string;
}

interface DashboardResponse {
  events: DriftEvent[];
  stats: {
    total: number;
    confirmed_drift: number;
    iac_changes: number;
    non_iac_changes: number;
  };
  remote_state_configured?: boolean;
  baseline: {
    imported_at: string;
  } | null;
}

interface LicenseInfo {
  valid: boolean;
  enforced: boolean;
  mode: string;
  customer: string | null;
  plan: string | null;
  tenant_id: string | null;
  expires_at: string | null;
  reason: string | null;
}

interface IacPrincipal {
  principal_id: string;
  display_name: string;
  source: 'env' | 'database';
  added_by: string | null;
  created_at: string | null;
}

interface NotificationWebhook {
  webhook_id: string;
  name: string;
  url_preview: string;
  channel_type: 'generic' | 'slack' | 'teams';
  min_severity: 'informational' | 'moderate' | 'high';
  enabled: boolean;
  created_by: string | null;
  created_at: string;
}

interface AuditEntry {
  audit_id: string;
  action: string;
  event_id: string | null;
  actor_id: string | null;
  actor_name: string | null;
  actor_email: string | null;
  details: string | null;
  created_at: string;
}

interface AuthenticatedUser {
  object_id: string;
  username: string;
  name: string;
  roles: string[];
  license?: LicenseInfo;
}

interface Props {
  apiScope: string;
}

class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

const roleRank: Record<string, number> = {
  viewer: 1,
  developer: 2,
  admin: 3,
};

function hasRole(user: AuthenticatedUser, role: string): boolean {
  const required = roleRank[role];
  return user.roles.some((assigned) => (roleRank[assigned.toLowerCase()] ?? 0) >= required);
}

function actorLabel(classification: string): string {
  if (classification === 'approved_iac') return 'IaC';
  if (classification === 'out_of_band') return 'Non-IaC';
  return 'Unclassified';
}

function formatTime(value: string | null, fallback: string): string {
  const date = new Date(value || fallback);
  if (Number.isNaN(date.getTime())) return value || fallback;
  return `${new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).format(date)} (IST)`;
}

function App({ apiScope }: Props): JSX.Element {
  const { instance } = useMsal();
  const [user, setUser] = useState<AuthenticatedUser | null>(null);
  const [dashboard, setDashboard] = useState<DashboardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [activeFilter, setActiveFilter] = useState('all');
  const [search, setSearch] = useState('');
  const [openEvents, setOpenEvents] = useState<Set<string>>(new Set());
  const [theme, setTheme] = useState(() => localStorage.getItem('drift-theme') || 'light');
  const [activeTab, setActiveTab] = useState<'dashboard' | 'settings'>('dashboard');
  const [notice, setNotice] = useState('');
  const [iacPrincipals, setIacPrincipals] = useState<IacPrincipal[]>([]);
  const [webhooks, setWebhooks] = useState<NotificationWebhook[]>([]);
  const [auditEntries, setAuditEntries] = useState<AuditEntry[]>([]);
  const [newSpnId, setNewSpnId] = useState('');
  const [newSpnName, setNewSpnName] = useState('');
  const [newHookName, setNewHookName] = useState('');
  const [newHookUrl, setNewHookUrl] = useState('');
  const [newHookChannel, setNewHookChannel] = useState<'teams' | 'slack' | 'generic'>('teams');
  const [newHookSeverity, setNewHookSeverity] = useState<'informational' | 'moderate' | 'high'>('moderate');

  const apiRequest = useCallback(async (url: string, init?: RequestInit): Promise<Response> => {
    const account = instance.getActiveAccount();
    if (!account) throw new Error('Sign in to continue.');
    let result: AuthenticationResult;
    try {
      result = await instance.acquireTokenSilent({ scopes: [apiScope], account });
    } catch (tokenError) {
      if (!(tokenError instanceof InteractionRequiredAuthError)) throw tokenError;
      result = await instance.acquireTokenPopup({ scopes: [apiScope], account });
    }

    const headers = new Headers(init?.headers);
    headers.set('Authorization', `Bearer ${result.accessToken}`);
    if (init?.body && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json');
    }
    return fetch(url, { ...init, headers });
  }, [apiScope, instance]);

  const fetchJson = useCallback(async <T,>(url: string, init?: RequestInit): Promise<T> => {
    const response = await apiRequest(url, init);
    if (!response.ok) {
      const body = await response.json().catch(() => ({})) as { detail?: string };
      throw new ApiError(body.detail || `Request failed (${response.status}).`, response.status);
    }
    return response.json() as Promise<T>;
  }, [apiRequest]);

  const refresh = useCallback(async (showSpinner = false): Promise<void> => {
    if (showSpinner) setBusy(true);
    try {
      const [profileResult, dashboardResult] = await Promise.allSettled([
        fetchJson<AuthenticatedUser>('/api/auth/me'),
        fetchJson<DashboardResponse>('/api/dashboard'),
      ]);
      if (profileResult.status === 'fulfilled') {
        setUser(profileResult.value);
      }
      if (dashboardResult.status === 'fulfilled') {
        setDashboard(dashboardResult.value);
      }
      if (profileResult.status === 'rejected') {
        throw profileResult.reason;
      }
      if (dashboardResult.status === 'rejected') {
        throw dashboardResult.reason;
      }
      setError('');
    } catch (refreshError) {
      setError(refreshError instanceof Error ? refreshError.message : 'Unable to load dashboard.');
    } finally {
      setLoading(false);
      setBusy(false);
    }
  }, [fetchJson]);

  const loadSettings = useCallback(async (): Promise<void> => {
    try {
      const [spnRes, hookRes, auditRes] = await Promise.all([
        fetchJson<{ principals: IacPrincipal[] }>('/api/settings/iac-principals'),
        fetchJson<{ webhooks: NotificationWebhook[] }>('/api/settings/webhooks'),
        fetchJson<{ entries: AuditEntry[] }>('/api/audit'),
      ]);
      setIacPrincipals(spnRes.principals);
      setWebhooks(hookRes.webhooks);
      setAuditEntries(auditRes.entries);
    } catch (settingsError) {
      setError(settingsError instanceof Error ? settingsError.message : 'Could not load settings.');
    }
  }, [fetchJson]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme === 'dark' ? 'dark' : 'light';
    localStorage.setItem('drift-theme', theme);
  }, [theme]);

  useEffect(() => {
    if (!instance.getActiveAccount()) {
      setLoading(false);
      return;
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), 30000);
    return () => window.clearInterval(timer);
  }, [instance, refresh]);

  useEffect(() => {
    if (activeTab === 'settings' && user && hasRole(user, 'admin')) {
      void loadSettings();
    }
  }, [activeTab, loadSettings, user]);

  const addSpn = async (event: React.FormEvent): Promise<void> => {
    event.preventDefault();
    setError('');
    setNotice('');
    setBusy(true);
    try {
      await fetchJson('/api/settings/iac-principals', {
        method: 'POST',
        body: JSON.stringify({ principal_id: newSpnId.trim(), display_name: newSpnName.trim() }),
      });
      setNewSpnId('');
      setNewSpnName('');
      setNotice('Terraform SPN added to whitelist.');
      await loadSettings();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not add SPN.');
    } finally {
      setBusy(false);
    }
  };

  const removeSpn = async (principalId: string): Promise<void> => {
    if (!window.confirm(`Remove ${principalId} from the Terraform SPN whitelist?`)) return;
    setError('');
    setNotice('');
    setBusy(true);
    try {
      await fetchJson(`/api/settings/iac-principals/${encodeURIComponent(principalId)}`, {
        method: 'DELETE',
      });
      setNotice('Terraform SPN removed from whitelist.');
      await loadSettings();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not remove SPN.');
    } finally {
      setBusy(false);
    }
  };

  const addWebhookConfig = async (event: React.FormEvent): Promise<void> => {
    event.preventDefault();
    setError('');
    setNotice('');
    setBusy(true);
    try {
      await fetchJson('/api/settings/webhooks', {
        method: 'POST',
        body: JSON.stringify({
          name: newHookName.trim(),
          url: newHookUrl.trim(),
          channel_type: newHookChannel,
          min_severity: newHookSeverity,
        }),
      });
      setNewHookName('');
      setNewHookUrl('');
      setNotice('Drift notification webhook saved.');
      await loadSettings();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not add webhook.');
    } finally {
      setBusy(false);
    }
  };

  const removeWebhookConfig = async (webhookId: string): Promise<void> => {
    if (!window.confirm('Delete this notification webhook?')) return;
    setError('');
    setNotice('');
    setBusy(true);
    try {
      await fetchJson(`/api/settings/webhooks/${encodeURIComponent(webhookId)}`, {
        method: 'DELETE',
      });
      setNotice('Notification webhook deleted.');
      await loadSettings();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not delete webhook.');
    } finally {
      setBusy(false);
    }
  };

  const testWebhookConfig = async (webhookId: string): Promise<void> => {
    setError('');
    setNotice('');
    setBusy(true);
    try {
      const result = await fetchJson<{ ok: boolean; status: string }>(
        `/api/settings/webhooks/${encodeURIComponent(webhookId)}/test`,
        { method: 'POST' },
      );
      setNotice(`Test notification sent (${result.status}).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Webhook test failed.');
    } finally {
      setBusy(false);
    }
  };

  const signIn = async (): Promise<void> => {
    setError('');
    try {
      const result = await instance.loginPopup({ scopes: [apiScope] });
      if (result.account) instance.setActiveAccount(result.account);
      await refresh(true);
    } catch (loginError) {
      setError(loginError instanceof Error ? loginError.message : 'Microsoft Entra sign-in failed.');
    }
  };

  const signOut = async (): Promise<void> => {
    const account = instance.getActiveAccount();
    if (account) await instance.logoutRedirect({ account });
  };

  const syncRemoteState = async (): Promise<void> => {
    setError('');
    setNotice('');
    setBusy(true);
    try {
      const result = await fetchJson<{ imported: number; source_revision: string | null }>(
        '/api/baselines/sync',
        { method: 'POST' },
      );
      setNotice(`Synced ${result.imported} resource(s) from remote Terraform state${result.source_revision ? ` (${result.source_revision})` : ''}.`);
      await refresh();
    } catch (syncError) {
      setError(syncError instanceof Error ? syncError.message : 'Could not sync remote Terraform state.');
      setBusy(false);
    }
  };

  const clearActivity = async (): Promise<void> => {
    if (!window.confirm('Clear all recorded activity? This cannot be undone. Baselines will not change.')) return;
    setBusy(true);
    try {
      await fetchJson('/api/alerts', { method: 'DELETE' });
      await refresh();
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : 'Could not clear activity.');
      setBusy(false);
    }
  };

  const setEventStatus = async (event: DriftEvent): Promise<void> => {
    const status = event.status === 'resolved' ? 'open' : 'resolved';
    setBusy(true);
    try {
      await fetchJson(`/api/alerts/${encodeURIComponent(event.event_id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ status }),
      });
      await refresh();
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : 'Could not update alert status.');
      setBusy(false);
    }
  };

  const filteredEvents = useMemo(() => {
    if (!dashboard) return [];
    const query = search.trim().toLowerCase();
    return dashboard.events.filter((event) => {
      const matchesSearch = `${event.resource_id} ${event.display_actor} ${event.operation || ''}`
        .toLowerCase().includes(query);
      const matchesFilter = activeFilter === 'all'
        || (activeFilter === 'drift' && event.drift_state === 'drift' && event.actor_classification === 'out_of_band')
        || (activeFilter === 'iac' && event.actor_classification === 'approved_iac')
        || (activeFilter === 'non_iac' && event.actor_classification === 'out_of_band');
      return matchesSearch && matchesFilter;
    });
  }, [activeFilter, dashboard, search]);

  const toggleDetails = (eventId: string): void => {
    setOpenEvents((current) => {
      const next = new Set(current);
      if (next.has(eventId)) next.delete(eventId);
      else next.add(eventId);
      return next;
    });
  };

  const isSignedIn = Boolean(instance.getActiveAccount());
  const canResolve = user ? hasRole(user, 'developer') : false;
  const canClear = user ? hasRole(user, 'admin') : false;

  if (!isSignedIn) {
    return (
      <main className="auth-page">
        <section className="auth-card">
          <a className="brand auth-brand" href="/" aria-label="Drift Detector home">
            <span className="brand-mark">D</span><span>Drift Detector<span className="brand-period">.</span></span>
          </a>
          <p className="eyebrow">AZURE INFRASTRUCTURE MONITORING</p>
          <h1>Sign in to your workspace</h1>
          <p className="subheading">Use your organization’s Microsoft Entra ID account to view infrastructure activity.</p>
          {error && <div className="error-banner" role="alert">{error}</div>}
        {notice && <div className="success-banner" role="status">{notice}</div>}
          <button className="refresh-button sign-in-button" type="button" onClick={() => void signIn()}>Sign in with Microsoft</button>
        </section>
      </main>
    );
  }

  const stats = dashboard?.stats ?? { total: 0, confirmed_drift: 0, iac_changes: 0, non_iac_changes: 0 };
  const baseline = dashboard?.baseline;

  return (
    <>
      <aside className="sidebar">
        <a className="brand" href="/" aria-label="Drift Detector home">
          <span className="brand-mark">D</span><span>Drift Detector<span className="brand-period">.</span></span>
        </a>
        <div className="sidebar-label">AZURE WORKSPACE</div>
        <button
          className={`nav-item nav-button${activeTab === 'dashboard' ? ' active' : ''}`}
          type="button"
          onClick={() => { setActiveTab('dashboard'); setNotice(''); }}
        >
          <span className="nav-indicator" />Drift monitoring
        </button>
        {canClear && (
          <button
            className={`nav-item nav-button${activeTab === 'settings' ? ' active' : ''}`}
            type="button"
            onClick={() => { setActiveTab('settings'); setNotice(''); }}
          >
            <span className="nav-indicator" />Settings &amp; audit
          </button>
        )}
        <div className="sidebar-foot">
          <span className="live-dot" /><span>Event listener</span><strong>Online</strong>
        </div>
      </aside>

      <main className="main-content">
        <header className="topbar">
          <div className="breadcrumb">CLOUD GOVERNANCE / AZURE{activeTab === 'settings' ? ' / SETTINGS' : ''}</div>
          <div className="topbar-actions">
            <span className="user-role" title={user?.username}>
              {user?.name || user?.username || 'Signed in'} · {user?.roles.length ? user.roles.join(', ') : 'Azure RBAC'}
            </span>
            <button className="theme-button" type="button" aria-pressed={theme === 'dark'} onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
              {theme === 'dark' ? 'Light mode' : 'Dark mode'}
            </button>
            {canClear && activeTab === 'dashboard' && dashboard?.remote_state_configured && (
              <button className="refresh-button" type="button" disabled={busy} onClick={() => void syncRemoteState()}>Sync remote state</button>
            )}
            {canClear && activeTab === 'dashboard' && <button className="clear-button" type="button" disabled={busy} onClick={() => void clearActivity()}>Clear activity</button>}
            <button
              className="refresh-button"
              type="button"
              disabled={busy}
              onClick={() => void (activeTab === 'settings' ? loadSettings() : refresh(true))}
            >
              {busy ? 'Refreshing…' : activeTab === 'settings' ? 'Refresh settings' : 'Refresh feed'}
            </button>
            <button className="theme-button" type="button" onClick={() => void signOut()}>Sign out</button>
          </div>
        </header>

        {activeTab === 'settings' && canClear ? (
          <>
            <section className="page-heading">
              <div>
                <p className="eyebrow">ENTERPRISE ADMINISTRATION</p>
                <h1>Settings &amp; audit</h1>
                <p className="subheading">Manage whitelisted Terraform SPNs, drift notification webhooks, license status, and admin audit logs.</p>
              </div>
            </section>

            {error && <div className="error-banner" role="alert">{error}</div>}
        {notice && <div className="success-banner" role="status">{notice}</div>}
            {notice && <div className="success-banner" role="status">{notice}</div>}

            <div className="settings-grid">
              <section className="settings-card">
                <h2>License</h2>
                <p className="settings-desc">Offline signed JWT validation. No external phone-home requests are made.</p>
                <div className="license-row">
                  <span className={`settings-badge${user?.license?.valid === false ? ' settings-badge-invalid' : ' settings-badge-env'}`}>
                    {user?.license?.mode || 'community'}
                  </span>
                  <span>Plan: <strong>{user?.license?.plan || 'Community'}</strong></span>
                  {user?.license?.customer && <span>Customer: <strong>{user.license.customer}</strong></span>}
                  {user?.license?.expires_at && <span>Expires: <strong>{formatTime(user.license.expires_at, user.license.expires_at)}</strong></span>}
                  {user?.license?.reason && <span>{user.license.reason}</span>}
                </div>
              </section>

              <section className="settings-card">
                <h2>Whitelisted Terraform SPNs</h2>
                <p className="settings-desc">Changes made by these object IDs or client IDs are recorded as approved IaC and refresh the baseline. All other changes are compared for drift.</p>
                <form className="settings-form" onSubmit={(e) => void addSpn(e)}>
                  <div className="settings-field">
                    <label htmlFor="spn-id">Principal Object ID / Client ID</label>
                    <input id="spn-id" required placeholder="e.g. 11b5751e-fe33-43ad-a2f0-6f752008b062" value={newSpnId} onChange={(e) => setNewSpnId(e.target.value)} />
                  </div>
                  <div className="settings-field">
                    <label htmlFor="spn-name">Friendly name</label>
                    <input id="spn-name" required placeholder="e.g. prod-terraform-spn" value={newSpnName} onChange={(e) => setNewSpnName(e.target.value)} />
                  </div>
                  <button className="refresh-button" type="submit" disabled={busy}>Add SPN</button>
                </form>
                <div className="table-scroll">
                  <table className="settings-table">
                    <thead><tr><th>NAME</th><th>PRINCIPAL ID</th><th>SOURCE</th><th>ADDED BY</th><th>ACTION</th></tr></thead>
                    <tbody>
                      {iacPrincipals.length === 0 ? (
                        <tr><td colSpan={5}>No Terraform SPNs whitelisted yet.</td></tr>
                      ) : iacPrincipals.map((spn) => (
                        <tr key={`${spn.source}-${spn.principal_id}`}>
                          <td><strong>{spn.display_name}</strong></td>
                          <td><code>{spn.principal_id}</code></td>
                          <td><span className={`settings-badge ${spn.source === 'env' ? 'settings-badge-env' : 'settings-badge-db'}`}>{spn.source}</span></td>
                          <td>{spn.added_by || '—'}</td>
                          <td>
                            {spn.source === 'database' ? (
                              <button className="clear-button" type="button" disabled={busy} onClick={() => void removeSpn(spn.principal_id)}>Remove</button>
                            ) : <span className="impact-empty">Read-only (env)</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              <section className="settings-card">
                <h2>Drift Alert Webhooks</h2>
                <p className="settings-desc">Send real-time notifications to Microsoft Teams, Slack, or any HTTPS webhook whenever confirmed out-of-band drift is detected.</p>
                <form className="settings-form" onSubmit={(e) => void addWebhookConfig(e)}>
                  <div className="settings-field">
                    <label htmlFor="hook-name">Name</label>
                    <input id="hook-name" required placeholder="e.g. Platform Teams Channel" value={newHookName} onChange={(e) => setNewHookName(e.target.value)} />
                  </div>
                  <div className="settings-field">
                    <label htmlFor="hook-url">HTTPS Webhook URL</label>
                    <input id="hook-url" type="url" required placeholder="https://hooks.slack.com/services/..." value={newHookUrl} onChange={(e) => setNewHookUrl(e.target.value)} />
                  </div>
                  <div className="settings-field">
                    <label htmlFor="hook-channel">Channel</label>
                    <select id="hook-channel" value={newHookChannel} onChange={(e) => setNewHookChannel(e.target.value as 'teams' | 'slack' | 'generic')}>
                      <option value="teams">Microsoft Teams</option>
                      <option value="slack">Slack</option>
                      <option value="generic">Generic JSON</option>
                    </select>
                  </div>
                  <div className="settings-field">
                    <label htmlFor="hook-severity">Min severity</label>
                    <select id="hook-severity" value={newHookSeverity} onChange={(e) => setNewHookSeverity(e.target.value as 'informational' | 'moderate' | 'high')}>
                      <option value="informational">Informational</option>
                      <option value="moderate">Moderate</option>
                      <option value="high">High</option>
                    </select>
                  </div>
                  <button className="refresh-button" type="submit" disabled={busy}>Add webhook</button>
                </form>
                <div className="table-scroll">
                  <table className="settings-table">
                    <thead><tr><th>NAME</th><th>DESTINATION</th><th>CHANNEL</th><th>MIN SEVERITY</th><th>ACTIONS</th></tr></thead>
                    <tbody>
                      {webhooks.length === 0 ? (
                        <tr><td colSpan={5}>No notification webhooks configured yet.</td></tr>
                      ) : webhooks.map((hook) => (
                        <tr key={hook.webhook_id}>
                          <td><strong>{hook.name}</strong></td>
                          <td><code>{hook.url_preview}</code></td>
                          <td><span className="settings-badge">{hook.channel_type}</span></td>
                          <td>{hook.min_severity}</td>
                          <td className="settings-actions">
                            <button className="refresh-button" type="button" disabled={busy} onClick={() => void testWebhookConfig(hook.webhook_id)}>Send test</button>
                            <button className="clear-button" type="button" disabled={busy} onClick={() => void removeWebhookConfig(hook.webhook_id)}>Remove</button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              <section className="settings-card">
                <h2>Admin Audit Trail</h2>
                <p className="settings-desc">Immutable log of alert status changes, cleared activity, SPN whitelist updates, and webhook changes.</p>
                <div className="table-scroll">
                  <table className="settings-table">
                    <thead><tr><th>TIME (IST)</th><th>ACTION</th><th>ACTOR</th><th>DETAILS</th></tr></thead>
                    <tbody>
                      {auditEntries.length === 0 ? (
                        <tr><td colSpan={4}>No audit entries recorded yet.</td></tr>
                      ) : auditEntries.map((entry) => (
                        <tr key={entry.audit_id}>
                          <td>{formatTime(entry.created_at, entry.created_at)}</td>
                          <td><span className="settings-badge">{entry.action}</span></td>
                          <td>{entry.actor_name || entry.actor_email || entry.actor_id || 'Unknown'}</td>
                          <td>{entry.details || entry.event_id || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            </div>
            <footer className="page-footer">DRIFT DETECTOR <span>·</span> ENTERPRISE ADMINISTRATION</footer>
          </>
        ) : (
          <>
        <section className="page-heading">
          <div>
            <p className="eyebrow">AZURE INFRASTRUCTURE MONITORING</p>
            <h1>Drift Detector</h1>
            <p className="subheading">See Azure changes, compare them with Terraform, and spot manual drift.</p>
          </div>
          <div className="updated-label"><span className="live-dot" /> LIVE EVENT MONITORING</div>
        </section>

        {error && <div className="error-banner" role="alert">{error}</div>}
        {notice && <div className="success-banner" role="status">{notice}</div>}

        <section className="metrics" aria-label="Event summary">
          <Metric label="ALL CHANGE EVENTS" value={stats.total} kind="total" />
          <Metric label="CONFIRMED DRIFT" value={stats.confirmed_drift} kind="drift" />
          <Metric label="TERRAFORM (IaC) CHANGES" value={stats.iac_changes} kind="iac" />
          <Metric label="MANUAL (NON-IaC) CHANGES" value={stats.non_iac_changes} kind="non-iac" />
        </section>

        <section className="feed-section">
          <div className="feed-toolbar">
            <div>
              <h2>Infrastructure activity</h2>
              <span className="feed-count">Every tracked change, with its Terraform origin and potential impact</span>
            </div>
            <label className="search-box">
              <span className="search-label">FILTER</span>
              <input type="search" placeholder="Resource, person, or change" autoComplete="off" value={search} onChange={(event) => setSearch(event.target.value)} />
            </label>
          </div>

          <div className="filter-row" role="group" aria-label="Filter events">
            {[
              ['all', 'All activity'],
              ['drift', 'Drift detected'],
              ['iac', 'Terraform changes'],
              ['non_iac', 'Manual changes'],
            ].map(([filter, label]) => (
              <button key={filter} className={`filter-button${activeFilter === filter ? ' selected' : ''}`} type="button" onClick={() => setActiveFilter(filter)}>{label}</button>
            ))}
            <span className="filter-spacer" /><span className="table-meta">Sorted by received time</span>
          </div>

          <section className="severity-legend" aria-label="Severity legend">
            <span className="legend-title">SEVERITY</span>
            <span className="legend-item"><span className="legend-dot legend-high" /><strong>High</strong> — confirmed data-loss risk, such as VM/disk deletion or disk resizing</span>
            <span className="legend-item"><span className="legend-dot legend-moderate" /><strong>Moderate</strong> — other confirmed baseline mismatch</span>
            <span className="legend-item"><span className="legend-dot legend-informational" /><strong>Informational</strong> — no confirmed drift or Terraform change</span>
          </section>

          <div className="table-scroll">
            <table>
              <thead>
                <tr><th>SEVERITY</th><th>RESOURCE / CHANGE</th><th>CHANGED BY</th><th>TIME (IST)</th><th>BASELINE RESULT</th><th title="Azure dependency references that may be affected by this change">POTENTIALLY AFFECTED RESOURCES</th></tr>
              </thead>
              <tbody>
                {loading ? (
                  <tr className="empty-row"><td colSpan={6}><strong>Loading activity…</strong></td></tr>
                ) : filteredEvents.length === 0 ? (
                  <tr className="empty-row"><td colSpan={6}><span className="empty-mark">0</span><strong>No Azure change events recorded</strong><span>No events are visible for the resources you have access to. Events appear here after Event Grid delivers them.</span></td></tr>
                ) : filteredEvents.map((event) => (
                  <EventRows
                    key={event.event_id}
                    event={event}
                    expanded={openEvents.has(event.event_id)}
                    canResolve={canResolve}
                    busy={busy}
                    onToggle={() => toggleDetails(event.event_id)}
                    onStatus={() => void setEventStatus(event)}
                  />
                ))}
              </tbody>
            </table>
          </div>

          <footer className="feed-footer">
            <span>MONITORED RESOURCES</span><strong>Network security groups · virtual machines · managed disks</strong>
            <span className="footer-separator" /><span>BASELINE SYNC</span>
            <strong>{baseline ? formatTime(baseline.imported_at, baseline.imported_at) : 'Awaiting CI/CD pipeline import'}</strong>
            <span className="footer-separator" /><span>AUTO-REFRESH</span><strong>30 seconds</strong>
          </footer>
        </section>
        <footer className="page-footer">DRIFT DETECTOR <span>·</span> AZURE INFRASTRUCTURE MONITORING</footer>
          </>
        )}
      </main>
    </>
  );
}

function Metric({ label, value, kind }: { label: string; value: number; kind: string }): JSX.Element {
  return <div className={`metric metric-${kind}`}><span className="metric-label">{label}</span><strong>{value}</strong></div>;
}

function EventRows({
  event,
  expanded,
  canResolve,
  busy,
  onToggle,
  onStatus,
}: {
  event: DriftEvent;
  expanded: boolean;
  canResolve: boolean;
  busy: boolean;
  onToggle: () => void;
  onStatus: () => void;
}): JSX.Element {
  const driftLabel = event.drift_state === 'drift' && event.actor_classification === 'unclassified'
    ? 'Mismatch (source unconfirmed)'
    : event.display_drift_state;
  const resourceName = event.resource_id.split('/').filter(Boolean).at(-1) || event.resource_id;

  return (
    <>
      <tr className="event-row">
        <td><span className={`severity severity-${event.severity}`}><span />{event.severity.toUpperCase()}</span></td>
        <td className="resource-cell">
          <span className="resource-name">{resourceName}</span>
          <span className="resource-id">{event.display_resource_type}</span>
          <details className="event-details" open={expanded} onToggle={(toggleEvent) => {
            if ((toggleEvent.currentTarget as HTMLDetailsElement).open !== expanded) onToggle();
          }}>
            <summary>{event.operation || event.event_type}</summary>
          </details>
          <span className={`event-status event-status-${event.status}`}>{event.status}</span>
        </td>
        <td><span className="actor-name">{event.display_actor}</span><span className={`actor-class actor-${event.actor_classification}`}>{actorLabel(event.actor_classification)}</span></td>
        <td className="time-cell"><time dateTime={event.event_time || event.received_at}>{formatTime(event.event_time, event.received_at)}</time><span>{event.event_type.replace('Microsoft.Resources.', '')}</span></td>
        <td><span className={`drift-state state-${event.drift_state}`}>{driftLabel}</span></td>
        <td>
          {event.affected_resources.length > 0 ? (
            <details className="affected-details">
              <summary>{event.affected_resources.length} linked resource{event.affected_resources.length === 1 ? '' : 's'}</summary>
              <ul>{event.affected_resources.map((resource) => (
                <li key={resource.id}><strong>{resource.name}</strong><span>{resource.label} - {resource.relationship}</span><code title={resource.id}>{resource.id}</code></li>
              ))}</ul>
            </details>
          ) : event.impact_analysis_status === 'unavailable' ? (
            <span className="impact-empty">Impact details are temporarily unavailable</span>
          ) : event.impact_analysis_status === 'checked' ? (
            <span className="impact-empty">No linked resources found</span>
          ) : <span className="impact-empty">Checked when drift is detected</span>}
        </td>
      </tr>
      {expanded && (
        <tr className="event-details-row">
          <td colSpan={6}>
            <div className="detail-content">
              <div className="detail-line"><span>Resource ID</span><code>{event.resource_id}</code></div>
              {event.actor_id && <div className="detail-line"><span>Principal ID</span><code>{event.actor_id}</code></div>}
              {event.caller_ip && <div className="detail-line"><span>Caller IP</span><code>{event.caller_ip}</code></div>}
              {canResolve && <button className="resolve-button" type="button" disabled={busy} onClick={onStatus}>{event.status === 'resolved' ? 'Reopen alert' : 'Resolve alert'}</button>}
              <div className="comparison-block">
                <div className="diff-panels">
                  <DiffPanel title="Expected (Baseline)" rows={event.comparison_rows} side="expected" />
                  <DiffPanel title="Actual (Azure)" rows={event.comparison_rows} side="actual" />
                </div>
              </div>
              {event.billing_note && <p className="billing-note">{event.billing_note}</p>}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

function DiffPanel({ title, rows, side }: { title: string; rows: DiffRow[]; side: 'expected' | 'actual' }): JSX.Element {
  return (
    <section className={`diff-panel diff-panel-${side}`} aria-label={title}>
      <strong>{title}</strong>
      <pre><code>{rows.map((row, index) => {
        const change = side === 'expected' ? row.expected_change : row.actual_change;
        const value = side === 'expected' ? row.expected : row.actual;
        return <span key={index} className={`diff-line${change ? ` diff-${change}` : ''}`}>{value ?? ''}</span>;
      })}</code></pre>
    </section>
  );
}

export default App;
