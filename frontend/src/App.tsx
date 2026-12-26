import { FormEvent, useCallback, useEffect, useState } from "react";

const API = (import.meta.env.VITE_API_BASE_URL ?? "/api/v1").replace(/\/$/, "");
type User = { id: string; email: string; display_name: string };
type Workspace = { id: string; name: string; slug: string; role: string };
type Member = { id: string; workspace_id: string; user_id: string; role: "admin" | "analyst" | "manager"; email: string; display_name: string };
type Provider = { id: string; workspace_id: string; name: string; provider_type: string; configuration: Record<string, unknown>; is_active: boolean };
type ReconciliationRun = { id: string; name: string; start_date: string; end_date: string; status: string; rules_snapshot: Record<string, unknown>; created_at: string };
type ProviderSync = { id: string; provider_connection_id: string; status: "pending" | "running" | "succeeded" | "failed"; started_at: string; finished_at: string | null; records_received: number; records_accepted: number; error_message: string | null; last_successful_sync_at: string | null };
type TransactionSummary = { id: string; transaction_date: string; amount: string; currency: string; description: string | null; reference: string | null; counterparty: string | null };
type MatchResult = { id: string; classification: string; issue_status: string | null; is_final: boolean; reason: Record<string, unknown>; source_a: TransactionSummary | null; source_b: TransactionSummary | null };
type PaginatedMatchResults = { items: MatchResult[]; page: number; page_size: number; total: number; total_pages: number };
type IssueNote = { id: string; match_result_id: string; body: string; created_at: string; author_user_id: string | null };
type RunHistoryEvent = { id: string; event_type: string; actor_display_name: string | null; actor_email: string | null; occurred_at: string; details: Record<string, unknown> };
type RunSummary = { run_id: string; status: string; total_results: number; classification_counts: Record<string, number>; open_issues: number; resolved_issues: number; ignored_issues: number; progress_percent: number };
type Dashboard = { workspace_id: string; total_runs: number; completed_runs: number; pending_runs: number; failed_runs: number; matched_results: number; open_issues: number; provider_connections: number; providers_with_successful_sync: number; recent_runs: ReconciliationRun[]; provider_health: { provider_id: string; name: string; provider_type: string; is_active: boolean; latest_sync_status: string | null; latest_sync_at: string | null; last_successful_sync_at: string | null }[] };
type ProviderPollingHealth = { enabled: boolean; running: boolean; interval_seconds: number; cycles_started: number; cycles_completed: number; provider_attempts: number; successful_syncs: number; failed_syncs: number; cycle_errors: number; last_cycle_started_at: string | null; last_cycle_finished_at: string | null };
type ResultFilters = { q: string; classification: string; issue_status: string; min_amount: string; max_amount: string; from_date: string; to_date: string; source_side: string; sort_by: string; sort_order: string };
const EMPTY_RESULT_FILTERS: ResultFilters = { q: "", classification: "", issue_status: "", min_amount: "", max_amount: "", from_date: "", to_date: "", source_side: "", sort_by: "date", sort_order: "asc" };

async function request<T>(path: string, token: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}`, ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? `Request failed (${response.status})`);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function App() {
  const [token, setToken] = useState(() => localStorage.getItem("reconcilex-token") ?? "");
  const [user, setUser] = useState<User | null>(null);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState("");
  const [members, setMembers] = useState<Member[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [runs, setRuns] = useState<ReconciliationRun[]>([]);
  const [dashboard, setDashboard] = useState<Dashboard | null>(null);
  const [pollingHealth, setPollingHealth] = useState<ProviderPollingHealth | null>(null);
  const [selectedRunId, setSelectedRunId] = useState("");
  const [runResults, setRunResults] = useState<MatchResult[]>([]);
  const [resultsPage, setResultsPage] = useState(1);
  const [resultsTotal, setResultsTotal] = useState(0);
  const [runSummary, setRunSummary] = useState<RunSummary | null>(null);
  const [resultFilters, setResultFilters] = useState<ResultFilters>(EMPTY_RESULT_FILTERS);
  const [issueNotes, setIssueNotes] = useState<IssueNote[]>([]);
  const [selectedIssueId, setSelectedIssueId] = useState("");
  const [runHistory, setRunHistory] = useState<RunHistoryEvent[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [runningRunId, setRunningRunId] = useState("");
  const [providerSyncs, setProviderSyncs] = useState<Record<string, ProviderSync | null>>({});
  const [syncingProviderId, setSyncingProviderId] = useState("");
  const [page, setPage] = useState<"overview" | "reconciliations" | "team" | "providers" | "settings">("overview");
  const [editingProvider, setEditingProvider] = useState<Provider | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [registerMode, setRegisterMode] = useState(false);

  const loadWorkspace = useCallback(async (id: string, auth: string) => {
    setMembers([]);
    setProviders([]);
    setRuns([]);
    setDashboard(null);
    setPollingHealth(null);
    setSelectedRunId("");
    setRunResults([]);
    setResultsPage(1);
    setResultsTotal(0);
    setRunSummary(null);
    setResultFilters(EMPTY_RESULT_FILTERS);
    setIssueNotes([]);
    setSelectedIssueId("");
    setRunHistory([]);
    setHistoryOpen(false);
    setProviderSyncs({});
    setBusy(true);
    setError("");
    try {
      const [team, connections, reconciliationRuns, workspaceDashboard, workerHealth] = await Promise.all([
        request<Member[]>(`/workspaces/${id}/members`, auth),
        request<Provider[]>(`/workspaces/${id}/providers`, auth),
        request<ReconciliationRun[]>(`/workspaces/${id}/runs`, auth),
        request<Dashboard>(`/workspaces/${id}/dashboard`, auth),
        request<ProviderPollingHealth>("/health/providers", auth),
      ]);
      setMembers(team); setProviders(connections); setRuns(reconciliationRuns); setDashboard(workspaceDashboard); setPollingHealth(workerHealth);
      const syncEntries = await Promise.all(connections.map(async (provider) => {
        try {
          const latest = await request<ProviderSync>(`/workspaces/${id}/providers/${provider.id}/syncs/latest`, auth);
          return [provider.id, latest] as const;
        } catch { return [provider.id, null] as const; }
      }));
      setProviderSyncs(Object.fromEntries(syncEntries));
    }
    catch (e) {
      setMembers([]);
      setProviders([]);
      setRuns([]);
      setDashboard(null);
      setPollingHealth(null);
      setProviderSyncs({});
      setError(e instanceof Error ? e.message : "Unable to load workspace.");
    }
    finally { setBusy(false); }
  }, []);

  useEffect(() => {
    if (!token) return;
    let active = true;
    Promise.all([request<User>("/auth/me", token), request<Workspace[]>("/workspaces", token)])
      .then(([me, list]) => {
        if (!active) return;
        setUser(me); setWorkspaces(list);
        const selected = list.find((w) => w.id === workspaceId)?.id ?? list[0]?.id ?? "";
        setWorkspaceId(selected);
        if (selected) void loadWorkspace(selected, token);
      })
      .catch((e) => { if (active) { signOut(); setError(e instanceof Error ? e.message : "Session expired."); } });
    return () => { active = false; };
  }, [token, loadWorkspace]);

  useEffect(() => {
    if (!token || !workspaceId || page !== "providers" || providers.length === 0) return;
    let active = true;
    const refreshSyncStatuses = async () => {
      const entries = await Promise.all(providers.map(async (provider) => {
        try {
          const latest = await request<ProviderSync>(`/workspaces/${workspaceId}/providers/${provider.id}/syncs/latest`, token);
          return [provider.id, latest] as const;
        } catch { return [provider.id, null] as const; }
      }));
      if (active) setProviderSyncs(Object.fromEntries(entries));
    };
    void refreshSyncStatuses();
    const intervalId = window.setInterval(() => void refreshSyncStatuses(), 30_000);
    return () => { active = false; window.clearInterval(intervalId); };
  }, [page, providers, token, workspaceId]);

  function signOut() {
    localStorage.removeItem("reconcilex-token"); setToken(""); setUser(null); setWorkspaces([]); setMembers([]); setWorkspaceId("");
  }

  async function authenticate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError("");
    const data = new FormData(event.currentTarget);
    const register = data.get("mode") === "register";
    const payload = register
      ? { email: data.get("email"), password: data.get("password"), display_name: data.get("display_name"), workspace_name: data.get("workspace_name") }
      : { email: data.get("email"), password: data.get("password") };
    try {
      const result = await fetch(`${API}/auth/${register ? "register" : "login"}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      const body = await result.json().catch(() => null);
      if (!result.ok) throw new Error(body?.detail ?? `Request failed (${result.status}). Check that the API is running and reachable.`);
      if (!body?.access_token || !body?.user) throw new Error("The API returned an invalid response. Check that the API is running and reachable.");
      localStorage.setItem("reconcilex-token", body.access_token); setToken(body.access_token); setUser(body.user);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to sign in."); }
    finally { setBusy(false); }
  }

  async function addMember(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!workspaceId) return;
    const data = new FormData(event.currentTarget); setBusy(true); setError("");
    try {
      await request<Member>(`/workspaces/${workspaceId}/members`, token, { method: "POST", body: JSON.stringify({ email: data.get("email"), role: data.get("role") }) });
      event.currentTarget.reset(); await loadWorkspace(workspaceId, token);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to add member."); }
    finally { setBusy(false); }
  }

  async function updateRole(member: Member, role: Member["role"]) {
    setError("");
    try {
      await request<Member>(`/workspaces/${workspaceId}/members/${member.user_id}`, token, { method: "PATCH", body: JSON.stringify({ role }) });
      await loadWorkspace(workspaceId, token);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to update role."); }
  }

  async function removeMember(member: Member) {
    setError("");
    try {
      await request<void>(`/workspaces/${workspaceId}/members/${member.user_id}`, token, { method: "DELETE" });
      await loadWorkspace(workspaceId, token);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to remove member."); }
  }

  async function saveProvider(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!workspaceId) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    setBusy(true); setError("");
    try {
      let configuration: Record<string, unknown>;
      let credentials: Record<string, unknown> | null | undefined;
      try {
        configuration = JSON.parse(String(data.get("configuration") || "{}"));
        const credentialText = String(data.get("credentials") || "").trim();
        credentials = credentialText ? JSON.parse(credentialText) : undefined;
        if (!configuration || Array.isArray(configuration) || typeof configuration !== "object") throw new Error("Configuration must be a JSON object.");
        if (credentials !== undefined && credentials !== null && (Array.isArray(credentials) || typeof credentials !== "object")) throw new Error("Credentials must be a JSON object.");
      } catch (e) { throw new Error(e instanceof Error ? e.message : "Invalid JSON."); }
      if (data.get("clear_credentials") === "on") credentials = null;
      const payload: Record<string, unknown> = {
        name: data.get("name"), provider_type: data.get("provider_type"), configuration,
      };
      if (credentials !== undefined) payload.credentials = credentials;
      if (editingProvider) payload.is_active = data.get("is_active") === "on";
      await request<Provider>(`/workspaces/${workspaceId}/providers${editingProvider ? `/${editingProvider.id}` : ""}`, token, {
        method: editingProvider ? "PATCH" : "POST", body: JSON.stringify(payload),
      });
      form.reset(); setEditingProvider(null); await loadWorkspace(workspaceId, token);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to save provider."); }
    finally { setBusy(false); }
  }

  async function createRun(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!workspaceId) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const matchingFields = ["reference", "description"].filter((field) => data.get(field) === "on");
    if (data.get("provider_a") === data.get("provider_b")) { setError("Choose two distinct providers."); return; }
    if (matchingFields.length === 0) { setError("Enable at least one matching field."); return; }
    setBusy(true); setError("");
    try {
      await request<ReconciliationRun>(`/workspaces/${workspaceId}/runs`, token, {
        method: "POST",
        body: JSON.stringify({
          name: data.get("name"),
          provider_ids: [data.get("provider_a"), data.get("provider_b")],
          start_date: data.get("start_date"), end_date: data.get("end_date"),
          matching_fields: matchingFields,
          date_tolerance_days: Number(data.get("date_tolerance_days")),
          amount_tolerance: data.get("amount_tolerance"),
        }),
      });
      form.reset();
      await loadWorkspace(workspaceId, token);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to create run."); }
    finally { setBusy(false); }
  }

  async function fetchRunResults(runId: string, pageNumber: number, filters: ResultFilters = resultFilters) {
    const params = new URLSearchParams({ page: String(pageNumber), page_size: "50" });
    Object.entries(filters).forEach(([key, value]) => { if (value) params.set(key, value); });
    const response = await request<PaginatedMatchResults>(`/workspaces/${workspaceId}/runs/${runId}/results?${params}`, token);
    setRunResults(response.items); setResultsPage(response.page); setResultsTotal(response.total);
  }

  async function fetchRunSummary(runId: string) {
    const summary = await request<RunSummary>(`/workspaces/${workspaceId}/runs/${runId}/summary`, token);
    setRunSummary(summary);
  }

  async function viewRunResults(run: ReconciliationRun) {
    setSelectedRunId(run.id); setRunResults([]); setResultsPage(1); setResultsTotal(0); setRunSummary(null); setIssueNotes([]); setSelectedIssueId(""); setRunHistory([]); setHistoryOpen(false); setError(""); setBusy(true);
    try {
      setResultFilters(EMPTY_RESULT_FILTERS);
      await Promise.all([fetchRunResults(run.id, 1, EMPTY_RESULT_FILTERS), fetchRunSummary(run.id)]);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to load run results."); }
    finally { setBusy(false); }
  }

  async function executeRun(run: ReconciliationRun) {
    setRunningRunId(run.id); setError("");
    try {
      await request(`/workspaces/${workspaceId}/runs/${run.id}/execute`, token, { method: "POST" });
      await loadWorkspace(workspaceId, token);
      setSelectedRunId(run.id); setResultsPage(1); setRunSummary(null); setIssueNotes([]); setSelectedIssueId(""); setRunHistory([]); setHistoryOpen(false); setBusy(true);
      await Promise.all([fetchRunResults(run.id, 1, EMPTY_RESULT_FILTERS), fetchRunSummary(run.id)]);
    } catch (e) {
      const message = e instanceof Error ? e.message : "Unable to execute run.";
      await loadWorkspace(workspaceId, token);
      setError(message);
    }
    finally { setRunningRunId(""); setBusy(false); }
  }

  function transactionSummary(record: TransactionSummary | null) {
    if (!record) return <span className="muted">No source record</span>;
    return <div className="transaction-summary"><strong>{record.amount} {record.currency}</strong><span>{record.transaction_date}</span><span>{record.description || "No description"}</span><span>Reference: {record.reference || "—"}</span><span>Counterparty: {record.counterparty || "—"}</span></div>;
  }

  async function refreshRunResults(runId: string) {
    await Promise.all([fetchRunResults(runId, resultsPage), fetchRunSummary(runId)]);
  }

  async function downloadRunCsv(run: ReconciliationRun) {
    setError("");
    try {
      const response = await fetch(`${API}/workspaces/${workspaceId}/runs/${run.id}/export.csv`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.detail ?? `Request failed (${response.status})`);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url; link.download = `reconcilex-run-${run.id}.csv`;
      document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to export run."); }
  }

  async function applyResultFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedRunId) return;
    const data = new FormData(event.currentTarget);
    const filters: ResultFilters = {
      q: String(data.get("q") ?? ""),
      classification: String(data.get("classification") ?? ""),
      issue_status: String(data.get("issue_status") ?? ""),
      min_amount: String(data.get("min_amount") ?? ""),
      max_amount: String(data.get("max_amount") ?? ""),
      from_date: String(data.get("from_date") ?? ""),
      to_date: String(data.get("to_date") ?? ""),
      source_side: String(data.get("source_side") ?? ""),
      sort_by: String(data.get("sort_by") ?? "date"),
      sort_order: String(data.get("sort_order") ?? "asc"),
    };
    setResultFilters(filters); setBusy(true); setError("");
    try { await fetchRunResults(selectedRunId, 1, filters); }
    catch (e) { setError(e instanceof Error ? e.message : "Unable to filter run results."); }
    finally { setBusy(false); }
  }

  async function changeResultsPage(pageNumber: number) {
    if (!selectedRunId || pageNumber < 1) return;
    setBusy(true); setError("");
    try { await fetchRunResults(selectedRunId, pageNumber); }
    catch (e) { setError(e instanceof Error ? e.message : "Unable to load result page."); }
    finally { setBusy(false); }
  }

  async function toggleRunHistory() {
    if (!selectedRunId) return;
    if (historyOpen) { setHistoryOpen(false); return; }
    setBusy(true); setError("");
    try {
      const history = await request<RunHistoryEvent[]>(`/workspaces/${workspaceId}/runs/${selectedRunId}/history`, token);
      setRunHistory(history); setHistoryOpen(true);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to load run history."); }
    finally { setBusy(false); }
  }

  async function updateIssueStatus(result: MatchResult, status: "in_review" | "resolved" | "ignored", reason?: string) {
    if (!selectedRunId) return;
    setError("");
    try {
      await request<MatchResult>(`/workspaces/${workspaceId}/runs/${selectedRunId}/results/${result.id}/status`, token, {
        method: "PATCH", body: JSON.stringify({ status, reason }),
      });
      await refreshRunResults(selectedRunId);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to update issue status."); }
  }

  async function openIssueNotes(result: MatchResult) {
    if (!selectedRunId) return;
    setSelectedIssueId(result.id); setIssueNotes([]); setError("");
    try {
      const notes = await request<IssueNote[]>(`/workspaces/${workspaceId}/runs/${selectedRunId}/results/${result.id}/notes`, token);
      setIssueNotes(notes);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to load issue notes."); }
  }

  async function addIssueNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedRunId || !selectedIssueId) return;
    const form = event.currentTarget;
    const body = new FormData(form).get("note");
    setError("");
    try {
      const note = await request<IssueNote>(`/workspaces/${workspaceId}/runs/${selectedRunId}/results/${selectedIssueId}/notes`, token, {
        method: "POST", body: JSON.stringify({ body }),
      });
      setIssueNotes((notes) => [...notes, note]);
      form.reset();
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to add note."); }
  }

  async function syncProvider(provider: Provider) {
    setSyncingProviderId(provider.id); setError("");
    try {
      await request<ProviderSync>(`/workspaces/${workspaceId}/providers/${provider.id}/syncs`, token, { method: "POST" });
      await loadWorkspace(workspaceId, token);
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to sync provider."); }
    finally { setSyncingProviderId(""); }
  }

  function editProvider(provider: Provider) {
    setEditingProvider(provider);
    requestAnimationFrame(() => {
      const form = document.getElementById("provider-form") as HTMLFormElement | null;
      if (!form) return;
      (form.elements.namedItem("name") as HTMLInputElement).value = provider.name;
      (form.elements.namedItem("provider_type") as HTMLInputElement).value = provider.provider_type;
      (form.elements.namedItem("configuration") as HTMLTextAreaElement).value = JSON.stringify(provider.configuration, null, 2);
      (form.elements.namedItem("is_active") as HTMLInputElement).checked = provider.is_active;
    });
  }

  if (!token || !user) return (
    <main className="auth-shell">
      <section className="auth-card" aria-labelledby="app-title">
        <p className="eyebrow">Transaction reconciliation platform</p><h1 id="app-title">ReconcileX</h1>
        <p className="muted">Sign in to your workspace or create an account to get started.</p>
        {error && <p className="alert" role="alert">{error}</p>}
        <form className="stack" onSubmit={authenticate}>
          <label>Email<input name="email" type="email" autoComplete="email" required /></label>
          <label>Password<input name="password" type="password" autoComplete="current-password" minLength={12} required /></label>
          <label>Account setup<select name="mode" value={registerMode ? "register" : "login"} onChange={(e) => setRegisterMode(e.target.value === "register")}><option value="login">Sign in</option><option value="register">Create a new workspace</option></select></label>
          {registerMode && <><label>Your name<input name="display_name" autoComplete="name" required /></label><label>Workspace name<input name="workspace_name" required /></label></>}
          <button disabled={busy}>{busy ? "Please wait…" : "Continue"}</button>
        </form>
      </section>
    </main>
  );

  const workspace = workspaces.find((item) => item.id === workspaceId);
  const isAdmin = workspace?.role === "admin";
  const pageTitles = {
    overview: "Overview",
    reconciliations: "Reconciliations",
    team: "Team",
    providers: "Providers",
    settings: "Settings",
  } as const;
  const pageDescriptions = {
    overview: "A snapshot of your workspace setup.",
    reconciliations: "Review and manage reconciliation runs.",
    team: `Manage who can access ${workspace?.name ?? "this workspace"}.`,
    providers: `Manage provider connections for ${workspace?.name ?? "this workspace"}.`,
    settings: "Workspace details and your access level.",
  } as const;
  const navItems = [
    { id: "overview", label: "Overview" },
    { id: "reconciliations", label: "Reconciliations" },
    { id: "team", label: "Team" },
    { id: "providers", label: "Providers" },
    { id: "settings", label: "Settings" },
  ] as const;
  return (
    <div className="layout">
      <aside className="sidebar"><div className="brand"><span className="brand-mark">R</span><strong>ReconcileX</strong></div>
        <nav aria-label="Main navigation">{navItems.map((item) => <button key={item.id} type="button" className={`nav-link ${page === item.id ? "selected" : ""}`} aria-current={page === item.id ? "page" : undefined} onClick={() => { setPage(item.id); setEditingProvider(null); }}>{item.label}</button>)}</nav>
        <div className="sidebar-user"><span className="avatar">{user.display_name.slice(0, 1).toUpperCase()}</span><div><strong>{user.display_name}</strong><small>{user.email}</small></div></div>
      </aside>
      <main className="content" id={page}>
        <header className="topbar"><div><span className="muted">Workspace</span><select aria-label="Select workspace" value={workspaceId} onChange={(e) => { setWorkspaceId(e.target.value); void loadWorkspace(e.target.value, token); }}>{workspaces.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></div><button className="button-quiet" onClick={signOut}>Sign out</button></header>
        <section className="page-heading"><div><p className="eyebrow">{workspace?.name ?? "Workspace"}</p><h1>{pageTitles[page]}</h1><p className="muted">{pageDescriptions[page]}</p></div><span className="role-pill">{workspace?.role}</span></section>
        {error && <p className="alert" role="alert">{error}</p>}
        {!workspace && <section className="panel empty-state"><h2>No workspace available</h2><p className="muted">Your account is not currently connected to a workspace. Ask a workspace administrator to add you.</p></section>}
        {workspace && page === "overview" && <>
          {busy ? <p className="muted page-loading" role="status">Loading workspace overview…</p> : <>
            <section className="overview-cards" aria-label="Workspace reconciliation summary">
              <article className="summary-card"><span className="summary-label">Completed runs</span><strong>{dashboard?.completed_runs ?? 0}<span className="summary-total"> / {dashboard?.total_runs ?? 0}</span></strong><span className="muted">{dashboard?.pending_runs ?? 0} pending · {dashboard?.failed_runs ?? 0} failed</span></article>
              <article className="summary-card"><span className="summary-label">Matched transactions</span><strong>{dashboard?.matched_results ?? 0}</strong><span className="muted">Across completed runs</span></article>
              <article className="summary-card"><span className="summary-label">Open issues</span><strong>{dashboard?.open_issues ?? 0}</strong><span className="muted">Open or in review</span></article>
            </section>
            <div className="overview-columns">
              <section className="panel"><div className="panel-heading"><div><h2>Recent runs</h2><p className="muted">Latest reconciliation activity.</p></div><button className="button-quiet" onClick={() => setPage("reconciliations")}>All runs</button></div>{dashboard?.recent_runs.length ? <div className="table-wrap"><table><thead><tr><th scope="col">Run</th><th scope="col">Status</th></tr></thead><tbody>{dashboard.recent_runs.map((run) => <tr key={run.id}><td>{run.name}</td><td>{run.status}</td></tr>)}</tbody></table></div> : <p className="empty">No runs yet.</p>}</section>
              <section className="panel"><div className="panel-heading"><div><h2>Provider health</h2><p className="muted">{dashboard?.providers_with_successful_sync ?? 0} of {dashboard?.provider_connections ?? 0} providers have synced successfully.</p></div><button className="button-quiet" onClick={() => setPage("providers")}>Providers</button></div>{dashboard?.provider_health.length ? <ul className="health-list">{dashboard.provider_health.map((provider) => <li key={provider.provider_id}><div><strong>{provider.name}</strong><span>{provider.provider_type}{!provider.is_active ? " · inactive" : ""}</span></div><span className={`status-pill ${provider.latest_sync_status === "succeeded" ? "active" : "inactive"}`}>{provider.latest_sync_status ?? "not synced"}</span></li>)}</ul> : <p className="empty">No providers configured.</p>}</section>
            </div>
            <section className="panel polling-health" aria-labelledby="polling-health-heading">
              <div className="panel-heading"><div><h2 id="polling-health-heading">Sync worker</h2><p className="muted">Aggregate background polling activity for this API process.</p></div><span className={`status-pill ${pollingHealth?.running ? "active" : "inactive"}`}>{pollingHealth?.running ? "running" : "stopped"}</span></div>
              <dl className="polling-metrics">
                <div><dt>Provider attempts</dt><dd>{pollingHealth?.provider_attempts ?? 0}</dd></div>
                <div><dt>Successful syncs</dt><dd>{pollingHealth?.successful_syncs ?? 0}</dd></div>
                <div><dt>Failed syncs</dt><dd>{pollingHealth?.failed_syncs ?? 0}</dd></div>
                <div><dt>Poll interval</dt><dd>{pollingHealth?.enabled ? `${pollingHealth.interval_seconds}s` : "Disabled"}</dd></div>
              </dl>
            </section>
            <section className="panel overview-next"><div><h2>Get started</h2><p className="muted">Set up provider connections and workspace access before creating reconciliation runs.</p></div><div className="quick-actions"><button type="button" className="button-quiet" onClick={() => setPage("providers")}>View providers</button><button type="button" onClick={() => setPage("team")}>Manage team</button></div></section>
          </>}
        </>}
        {workspace && page === "reconciliations" && <>
          <section className="panel" aria-labelledby="runs-heading">
            <div className="panel-heading"><div><h2 id="runs-heading">Reconciliation runs</h2><p className="muted">Runs retain their configuration snapshot when created.</p></div></div>
            {runs.length === 0 ? <p className="empty">No reconciliation runs yet.</p> : <div className="table-wrap"><table><thead><tr><th scope="col">Run</th><th scope="col">Date range</th><th scope="col">Status</th><th scope="col">Actions</th></tr></thead><tbody>{runs.map((run) => <tr key={run.id}><td><strong>{run.name}</strong></td><td>{run.start_date} – {run.end_date}</td><td><span className={`status-pill ${run.status === "completed" ? "active" : "inactive"}`}>{run.status}</span></td><td className="actions">{run.status === "pending" ? <button disabled={runningRunId === run.id} onClick={() => void executeRun(run)}>{runningRunId === run.id ? "Running…" : "Run now"}</button> : run.status === "completed" ? <><button className="button-quiet" onClick={() => void viewRunResults(run)}>View results</button> <button className="button-quiet" onClick={() => void downloadRunCsv(run)}>Export CSV</button></> : <span className="muted">Unavailable</span>}</td></tr>)}</tbody></table></div>}
          </section>
          {selectedRunId && <section className="panel" aria-labelledby="run-results-heading">
            <div className="panel-heading"><div><h2 id="run-results-heading">Run results</h2><p className="muted">{resultsTotal} classified records. Each row keeps its source comparison and explanation.</p></div><button type="button" className="button-quiet" onClick={() => void toggleRunHistory()} aria-expanded={historyOpen}>{historyOpen ? "Hide history" : "View history"}</button></div>
            {runSummary && <section className="run-summary" aria-label="Run totals"><div><strong>{runSummary.total_results}</strong><span>Total results</span></div><div><strong>{runSummary.classification_counts.matched ?? 0}</strong><span>Matched</span></div><div><strong>{runSummary.open_issues}</strong><span>Open issues</span></div><div><strong>{runSummary.resolved_issues}</strong><span>Resolved</span></div><div className="progress-summary"><span>Run progress</span><progress max="100" value={runSummary.progress_percent}>{runSummary.progress_percent}%</progress><small>{runSummary.progress_percent}% complete</small></div></section>}
            <form key={selectedRunId} className="result-filters" onSubmit={applyResultFilters}>
              <label>Search<input name="q" defaultValue={resultFilters.q} placeholder="Reference, description, counterparty" /></label>
              <label>Classification<select name="classification" defaultValue={resultFilters.classification}><option value="">All</option><option value="matched">Matched</option><option value="missing_from_source_a">Missing from A</option><option value="missing_from_source_b">Missing from B</option><option value="duplicate">Duplicate</option><option value="mismatch">Mismatch</option><option value="needs_review">Needs review</option></select></label>
              <label>Issue status<select name="issue_status" defaultValue={resultFilters.issue_status}><option value="">All</option><option value="open">Open</option><option value="in_review">In review</option><option value="resolved">Resolved</option><option value="ignored">Ignored</option></select></label>
              <label>Source<select name="source_side" defaultValue={resultFilters.source_side}><option value="">Either</option><option value="A">Source A</option><option value="B">Source B</option></select></label>
              <label>Min amount<input name="min_amount" type="number" step="0.0001" defaultValue={resultFilters.min_amount} /></label>
              <label>Max amount<input name="max_amount" type="number" step="0.0001" defaultValue={resultFilters.max_amount} /></label>
              <label>From date<input name="from_date" type="date" defaultValue={resultFilters.from_date} /></label>
              <label>To date<input name="to_date" type="date" defaultValue={resultFilters.to_date} /></label>
              <label>Sort by<select name="sort_by" defaultValue={resultFilters.sort_by}><option value="date">Date</option><option value="amount">Amount</option><option value="classification">Classification</option><option value="created_at">Created</option></select></label>
              <label>Sort order<select name="sort_order" defaultValue={resultFilters.sort_order}><option value="asc">Ascending</option><option value="desc">Descending</option></select></label>
              <button>Apply filters</button>
            </form>
            {busy ? <p role="status" className="muted">Loading results…</p> : runResults.length === 0 ? <p className="empty">This run has no result records.</p> : <div className="table-wrap"><table className="results-table"><thead><tr><th scope="col">Classification</th><th scope="col">Source A</th><th scope="col">Source B</th><th scope="col">Explanation</th><th scope="col">Review</th></tr></thead><tbody>{runResults.map((result) => <tr key={result.id}><td><span className="status-pill inactive">{result.classification.replaceAll("_", " ")}</span></td><td>{transactionSummary(result.source_a)}</td><td>{transactionSummary(result.source_b)}</td><td><details><summary>View comparison</summary><pre>{JSON.stringify(result.reason, null, 2)}</pre></details></td><td>{result.issue_status ? <div className="review-actions"><span className={`status-pill ${result.is_final ? "active" : "inactive"}`}>{result.issue_status.replaceAll("_", " ")}</span>{!result.is_final && <><button className="button-quiet" onClick={() => void updateIssueStatus(result, "in_review")}>Review</button><button className="button-quiet" onClick={() => void updateIssueStatus(result, "resolved")}>Resolve</button><details><summary>Ignore</summary><form className="ignore-form" onSubmit={(event) => { event.preventDefault(); const reason = String(new FormData(event.currentTarget).get("reason") ?? ""); void updateIssueStatus(result, "ignored", reason); }}><label>Reason<input name="reason" required maxLength={1000} /></label><button>Confirm ignore</button></form></details></>}<button className="button-quiet" onClick={() => void openIssueNotes(result)}>Notes</button></div> : <span className="muted">No issue</span>}</td></tr>)}</tbody></table></div>}
            {!busy && resultsTotal > 0 && <div className="result-pagination"><span className="muted">Page {resultsPage} of {Math.ceil(resultsTotal / 50)}</span><div><button className="button-quiet" disabled={resultsPage <= 1} onClick={() => void changeResultsPage(resultsPage - 1)}>Previous</button> <button className="button-quiet" disabled={resultsPage >= Math.ceil(resultsTotal / 50)} onClick={() => void changeResultsPage(resultsPage + 1)}>Next</button></div></div>}
            {selectedIssueId && <section className="issue-notes" aria-label="Issue notes"><h3>Notes</h3>{issueNotes.length === 0 ? <p className="muted">No notes added yet.</p> : <ul>{issueNotes.map((note) => <li key={note.id}><p>{note.body}</p><small>{new Date(note.created_at).toLocaleString()}</small></li>)}</ul>}<form className="note-form" onSubmit={addIssueNote}><label>Add a note<textarea name="note" rows={3} maxLength={5000} required /></label><button>Add note</button></form></section>}
            {historyOpen && <section className="run-history" aria-label="Run history"><h3>Run history</h3>{runHistory.length === 0 ? <p className="muted">No history events recorded.</p> : <ol>{runHistory.map((event) => <li key={event.id}><div><strong>{event.event_type.replaceAll("_", " ")}</strong><span>{event.actor_display_name ?? "System"}{event.actor_email ? ` · ${event.actor_email}` : ""}</span><time dateTime={event.occurred_at}>{new Date(event.occurred_at).toLocaleString()}</time></div><details><summary>Event details</summary><pre>{JSON.stringify(event.details, null, 2)}</pre></details></li>)}</ol>}</section>}
          </section>}
          <section className="panel run-panel"><div><h2>Create a reconciliation run</h2><p className="muted">Select two active providers and configure the comparison window.</p></div>
            {providers.filter((provider) => provider.is_active).length < 2 ? <p className="empty">Configure at least two active providers before creating a run.</p> : <form className="run-form" onSubmit={createRun}>
              <label>Run name<input name="name" required maxLength={200} /></label>
              <div className="form-grid"><label>Provider A<select name="provider_a" required>{providers.filter((provider) => provider.is_active).map((provider) => <option key={provider.id} value={provider.id}>{provider.name}</option>)}</select></label><label>Provider B<select name="provider_b" required>{providers.filter((provider) => provider.is_active).map((provider) => <option key={provider.id} value={provider.id}>{provider.name}</option>)}</select></label></div>
              <div className="form-grid"><label>Start date<input type="date" name="start_date" required /></label><label>End date<input type="date" name="end_date" required /></label></div>
              <div className="form-grid"><label>Date tolerance (days)<input type="number" name="date_tolerance_days" min="0" max="31" defaultValue="1" required /></label><label>Amount tolerance<input type="number" name="amount_tolerance" min="0" step="0.0001" defaultValue="0.50" required /></label></div>
              <fieldset className="matching-fields"><legend>Enabled matching fields</legend><label className="check-label"><input type="checkbox" name="reference" defaultChecked /> Reference</label><label className="check-label"><input type="checkbox" name="description" /> Description</label></fieldset>
              <button disabled={busy}>{busy ? "Creating…" : "Create run"}</button>
            </form>}
          </section>
        </>}
        {workspace && page === "settings" && <section className="panel settings-panel" aria-labelledby="workspace-details-heading">
          <div className="panel-heading"><div><h2 id="workspace-details-heading">Workspace details</h2><p className="muted">Basic information about your workspace.</p></div></div>
          <dl className="details-list"><div><dt>Workspace name</dt><dd>{workspace.name}</dd></div><div><dt>Workspace slug</dt><dd><code>{workspace.slug}</code></dd></div><div><dt>Your access</dt><dd className="capitalize">{workspace.role}</dd></div><div><dt>Signed in as</dt><dd>{user.display_name} <span className="muted">({user.email})</span></dd></div></dl>
          <p className="muted settings-note">Workspace changes are managed by an administrator. Contact your admin if these details need to change.</p>
        </section>}
        {workspace && page === "team" && <><section className="panel"><div className="panel-heading"><div><h2>Members</h2><p className="muted">{members.length} people have access to this workspace.</p></div></div>
          {busy ? <p className="muted" role="status">Loading team…</p> : members.length === 0 ? <p className="empty">No members found.</p> : <div className="table-wrap"><table><thead><tr><th scope="col">Member</th><th scope="col">Role</th>{isAdmin && <th scope="col"><span className="sr-only">Actions</span></th>}</tr></thead><tbody>{members.map((member) => <tr key={member.id}><td><div className="member-cell"><span className="avatar small">{member.display_name.slice(0, 1).toUpperCase()}</span><div><strong>{member.display_name}</strong><small>{member.email}</small></div></div></td><td>{isAdmin ? <select aria-label={`Role for ${member.display_name}`} value={member.role} onChange={(e) => void updateRole(member, e.target.value as Member["role"])}><option value="admin">Admin</option><option value="analyst">Analyst</option><option value="manager">Manager</option></select> : <span className="role-pill">{member.role}</span>}</td>{isAdmin && <td className="actions"><button className="button-danger" onClick={() => void removeMember(member)} aria-label={`Remove ${member.display_name}`}>Remove</button></td>}</tr>)}</tbody></table></div>}
        </section>
        {isAdmin && <section className="panel add-panel"><div><h2>Add a member</h2><p className="muted">The person must already have a ReconcileX account.</p></div><form className="add-form" onSubmit={addMember}><label>Email address<input name="email" type="email" required /></label><label>Workspace role<select name="role" defaultValue="analyst"><option value="analyst">Analyst</option><option value="manager">Manager</option><option value="admin">Admin</option></select></label><button disabled={busy}>Add member</button></form></section>}</>}
        {workspace && page === "providers" && <>
          <section className="panel"><div className="panel-heading"><div><h2>Provider connections</h2><p className="muted">Credentials are encrypted at rest and never shown after saving.</p></div></div>
            {busy ? <p className="muted" role="status">Loading providers…</p> : providers.length === 0 ? <p className="empty">No providers configured yet.</p> : <div className="table-wrap"><table><thead><tr><th scope="col">Provider</th><th scope="col">Type</th><th scope="col">Connection</th><th scope="col">Latest sync</th>{isAdmin && <th scope="col">Actions</th>}</tr></thead><tbody>{providers.map((provider) => { const latest = providerSyncs[provider.id]; return <tr key={provider.id}><td><strong>{provider.name}</strong></td><td>{provider.provider_type}</td><td><span className={`status-pill ${provider.is_active ? "active" : "inactive"}`}>{provider.is_active ? "Active" : "Inactive"}</span></td><td>{latest ? <><span className={`status-pill ${latest.status === "succeeded" ? "active" : "inactive"}`}>{latest.status}{latest.status === "succeeded" ? ` · ${latest.records_accepted} records` : ""}</span>{latest.status === "failed" && latest.error_message && <small className="sync-last-success">{latest.error_message}</small>}{latest.last_successful_sync_at && <small className="sync-last-success">Last success: {new Date(latest.last_successful_sync_at).toLocaleString()}</small>}</> : <span className="muted">Not synced</span>}</td>{isAdmin && <td className="actions"><button className="button-quiet" onClick={() => void syncProvider(provider)} disabled={!provider.is_active || syncingProviderId === provider.id}>{syncingProviderId === provider.id ? "Syncing…" : "Sync now"}</button> <button className="button-quiet" onClick={() => editProvider(provider)}>Edit</button></td>}</tr>; })}</tbody></table></div>}
          </section>
          {isAdmin && <section className="panel provider-panel"><div><h2>{editingProvider ? "Edit provider" : "Add a provider"}</h2><p className="muted">Use JSON objects for provider configuration and credentials.</p></div>
            <form id="provider-form" className="provider-form" onSubmit={saveProvider}>
              <div className="form-grid"><label>Connection name<input name="name" required maxLength={200} /></label><label>Provider type<input name="provider_type" required maxLength={100} placeholder="mock_bank" /></label></div>
              <label>Configuration JSON<textarea name="configuration" defaultValue="{}" rows={4} spellCheck={false} /></label>
              <label>Credentials JSON<textarea name="credentials" rows={3} spellCheck={false} placeholder={editingProvider ? "Leave blank to keep current credentials" : "Optional"} /></label>
              {editingProvider && <div className="provider-options"><label className="check-label"><input name="is_active" type="checkbox" defaultChecked={editingProvider.is_active} /> Connection is active</label><label className="check-label"><input name="clear_credentials" type="checkbox" /> Clear saved credentials</label></div>}
              <div className="form-actions"><button disabled={busy}>{editingProvider ? "Save changes" : "Add provider"}</button>{editingProvider && <button className="button-quiet" type="button" onClick={() => setEditingProvider(null)}>Cancel</button>}</div>
            </form>
          </section>}
        </>}
      </main>
    </div>
  );
}
