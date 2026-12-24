import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import {
  fetchAgentRunDetail,
  fetchAgentRuns,
  fetchHealth,
  runAgentGoal,
} from "../services/agentApi.js";

const ChatWorkspace = lazy(() => import("../components/ChatWorkspace.jsx"));
const NoticeIntelligenceHub = lazy(() =>
  import("../components/NoticeIntelligenceHub.jsx")
);
const OpportunitiesHub = lazy(() => import("../components/OpportunitiesHub.jsx"));
const StudentDashboard = lazy(() => import("../components/StudentDashboard.jsx"));

function TabFallback() {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex items-center justify-center rounded-2xl border border-slate-800 bg-[#101a2d] py-16 text-sm text-slate-400"
    >
      <div className="mr-3 h-4 w-4 animate-spin rounded-full border-2 border-indigo-400 border-t-transparent" />
      Loading workspace module...
    </div>
  );
}

const SAMPLE_PROFILE = {
  cgpa: "8.29",
  branch: "Electrical Engineering",
  activeBacklogs: "0",
};

const SAMPLE_GOALS = {
  eligibility:
    "Check whether a student is eligible for the sample placement opportunity",
  overview: "Show the sample placement opportunity overview",
};

function formatDate(value) {
  if (!value) return "Date unavailable";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "Date unavailable"
    : date.toLocaleString();
}

function formatRuleLabel(rule) {
  if (!rule) return "Criterion";
  return String(rule)
    .replace(/_/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

function extractToolPayload(runData, toolName) {
  if (!runData) return null;

  const observations = Array.isArray(runData.observations)
    ? runData.observations
    : [];
  for (let i = observations.length - 1; i >= 0; i -= 1) {
    const obs = observations[i];
    if (
      obs?.tool_name === toolName &&
      obs?.success &&
      obs?.data &&
      Object.keys(obs.data).length > 0
    ) {
      return obs.data;
    }
  }

  const trace = Array.isArray(runData.execution_trace)
    ? runData.execution_trace
    : [];
  for (let i = trace.length - 1; i >= 0; i -= 1) {
    const entry = trace[i];
    if (
      entry?.tool_name === toolName &&
      entry?.status === "success" &&
      entry?.result &&
      Object.keys(entry.result).length > 0
    ) {
      return entry.result;
    }
  }

  return null;
}

function StatusBadge({ status }) {
  const normalized = String(status || "unknown").toLowerCase();

  const styles = {
    completed: "bg-emerald-400/10 text-emerald-300 border-emerald-400/20",
    success: "bg-emerald-400/10 text-emerald-300 border-emerald-400/20",
    pass: "bg-emerald-400/10 text-emerald-300 border-emerald-400/20",
    eligible: "bg-emerald-400/10 text-emerald-300 border-emerald-400/20",
    failed: "bg-red-400/10 text-red-300 border-red-400/20",
    fail: "bg-red-400/10 text-red-300 border-red-400/20",
    ineligible: "bg-red-400/10 text-red-300 border-red-400/20",
    running: "bg-blue-400/10 text-blue-300 border-blue-400/20",
    pending: "bg-amber-400/10 text-amber-300 border-amber-400/20",
  };

  return (
    <span
      className={`inline-flex rounded-full border px-3 py-1 text-xs font-semibold uppercase tracking-wide ${
        styles[normalized] || "border-slate-700 bg-slate-800 text-slate-300"
      }`}
    >
      {normalized}
    </span>
  );
}

function SectionTitle({ eyebrow, title, description }) {
  return (
    <div className="mb-5">
      <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-400">
        {eyebrow}
      </p>
      <h2 className="mt-2 text-xl font-bold text-white">{title}</h2>
      {description && (
        <p className="mt-1 text-sm text-slate-400">{description}</p>
      )}
    </div>
  );
}

function EligibilityEvidenceCard({ eligibility }) {
  if (!eligibility || !Array.isArray(eligibility.checked_conditions)) {
    return null;
  }

  const isEligible = Boolean(eligibility.eligible);

  return (
    <div
      className={`mt-6 rounded-xl border p-5 ${
        isEligible
          ? "border-emerald-500/30 bg-emerald-500/5"
          : "border-red-500/30 bg-red-500/5"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="text-xs font-bold uppercase tracking-[0.2em] text-slate-400">
            Deterministic Eligibility Evaluation
          </p>
          <p className="mt-1 text-sm font-semibold text-white">
            {eligibility.summary}
          </p>
        </div>
        <StatusBadge status={isEligible ? "eligible" : "ineligible"} />
      </div>

      <div className="mt-4 space-y-2.5">
        {eligibility.checked_conditions.map((condition, index) => (
          <div
            key={condition.rule || index}
            className="rounded-lg border border-slate-800 bg-[#0a1221] p-3.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm font-semibold text-slate-100">
                {formatRuleLabel(condition.rule)}
              </p>
              <StatusBadge status={condition.passed ? "pass" : "fail"} />
            </div>
            <p className="mt-1.5 text-xs text-slate-400">
              <span className="font-medium text-slate-300">Student:</span>{" "}
              {condition.student_value}{" "}
              <span className="mx-1.5 text-slate-600">·</span>
              <span className="font-medium text-slate-300">Required:</span>{" "}
              {condition.required_value}
            </p>
            <p className="mt-1.5 text-xs leading-5 text-slate-300">
              {condition.explanation}
            </p>
          </div>
        ))}
      </div>

      {Array.isArray(eligibility.rejection_reasons) &&
        eligibility.rejection_reasons.length > 0 && (
          <div className="mt-4 rounded-lg border border-red-500/20 bg-red-500/10 p-3.5">
            <p className="text-xs font-bold uppercase tracking-wider text-red-300">
              Rejection reasons
            </p>
            <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-red-200">
              {eligibility.rejection_reasons.map((reason, idx) => (
                <li key={idx}>{reason}</li>
              ))}
            </ul>
          </div>
        )}
    </div>
  );
}

function OpportunityOverviewCard({ overview }) {
  if (!overview || !overview.company_name) {
    return null;
  }

  const criteria = overview.eligibility_criteria || {};

  return (
    <div className="mt-6 rounded-xl border border-slate-800 bg-[#0a1221] p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-400">
            Placement Opportunity Overview
          </p>
          <h3 className="mt-1 text-base font-bold text-white">
            {overview.company_name} — {overview.role}
          </h3>
          <p className="mt-1 text-xs text-slate-400">
            {overview.location} · CTC: {overview.ctc_lpa} LPA · Deadline:{" "}
            {overview.application_deadline}
          </p>
        </div>
        {overview.is_sample_data && (
          <span className="rounded-full border border-amber-400/30 bg-amber-400/10 px-3 py-1 text-xs font-semibold text-amber-300">
            Sample Demo Data
          </span>
        )}
      </div>

      {criteria.min_cgpa !== undefined && (
        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          <div className="rounded-lg border border-slate-800/80 bg-[#101a2d] p-3">
            <p className="text-xs text-slate-500">Minimum CGPA</p>
            <p className="mt-1 text-sm font-bold text-white">
              {criteria.min_cgpa}
            </p>
          </div>
          <div className="rounded-lg border border-slate-800/80 bg-[#101a2d] p-3">
            <p className="text-xs text-slate-500">Max Active Backlogs</p>
            <p className="mt-1 text-sm font-bold text-white">
              {criteria.max_active_backlogs}
            </p>
          </div>
          <div className="rounded-lg border border-slate-800/80 bg-[#101a2d] p-3">
            <p className="text-xs text-slate-500">Eligible Branches</p>
            <p className="mt-1 text-xs font-medium text-slate-200">
              {Array.isArray(criteria.eligible_branches)
                ? criteria.eligible_branches.join(", ")
                : "N/A"}
            </p>
          </div>
        </div>
      )}

      {Array.isArray(overview.selection_rounds) &&
        overview.selection_rounds.length > 0 && (
          <div className="mt-4">
            <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
              Selection rounds
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              {overview.selection_rounds.map((round, idx) => (
                <span
                  key={idx}
                  className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1 text-xs text-slate-300"
                >
                  {idx + 1}. {round}
                </span>
              ))}
            </div>
          </div>
        )}
    </div>
  );
}

export default function HomePage({ authIdentity = null, onLogout = null }) {
  const [activeTab, setActiveTab] = useState("dashboard");
  const [goal, setGoal] = useState("");
  const [maxIterations, setMaxIterations] = useState(5);

  const [includeProfile, setIncludeProfile] = useState(true);
  const [cgpa, setCgpa] = useState("");
  const [branch, setBranch] = useState("");
  const [activeBacklogs, setActiveBacklogs] = useState("0");

  const [loading, setLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [healthStatus, setHealthStatus] = useState("checking");

  const [history, setHistory] = useState([]);
  const [result, setResult] = useState(null);
  const [selectedRun, setSelectedRun] = useState(null);
  const [error, setError] = useState("");
  const [detailError, setDetailError] = useState("");
  const [historyError, setHistoryError] = useState("");

  const resultSectionRef = useRef(null);
  const healthRequestIdRef = useRef(0);
  const healthAbortRef = useRef(null);

  const checkBackendHealth = useCallback(async ({ showChecking = false } = {}) => {
    healthAbortRef.current?.abort();
    const controller = new AbortController();
    healthAbortRef.current = controller;
    const requestId = ++healthRequestIdRef.current;

    if (showChecking) {
      setHealthStatus("checking");
    }

    try {
      await fetchHealth({ signal: controller.signal });
      if (healthRequestIdRef.current === requestId) {
        setHealthStatus("online");
      }
    } catch (err) {
      // Ignore unmount/superseded aborts so StrictMode or newer checks never flip status offline
      if (err?.isCallerAbort || err?.name === "AbortError") {
        return;
      }
      if (healthRequestIdRef.current === requestId) {
        setHealthStatus("offline");
      }
    }
  }, []);

  const loadHistory = useCallback(async () => {
    setHistoryLoading(true);
    setHistoryError("");

    try {
      const data = await fetchAgentRuns(50);
      setHistory(Array.isArray(data) ? data : []);
    } catch (err) {
      setHistoryError(err.message);
    } finally {
      setHistoryLoading(false);
    }
  }, []);

  useEffect(() => {
    loadHistory();
  }, [loadHistory]);

  // Dedicated, race-safe health monitor with automatic recovery after backend restarts
  useEffect(() => {
    checkBackendHealth({ showChecking: true });

    const onVisibilityOrOnline = () => {
      if (typeof document === "undefined" || document.visibilityState === "visible") {
        checkBackendHealth();
      }
    };

    window.addEventListener("online", onVisibilityOrOnline);
    window.addEventListener("focus", onVisibilityOrOnline);
    document.addEventListener("visibilitychange", onVisibilityOrOnline);

    return () => {
      healthAbortRef.current?.abort();
      window.removeEventListener("online", onVisibilityOrOnline);
      window.removeEventListener("focus", onVisibilityOrOnline);
      document.removeEventListener("visibilitychange", onVisibilityOrOnline);
    };
  }, [checkBackendHealth]);

  useEffect(() => {
    const intervalMs = healthStatus === "offline" ? 5000 : 25000;
    const timer = setInterval(() => {
      checkBackendHealth();
    }, intervalMs);
    return () => clearInterval(timer);
  }, [healthStatus, checkBackendHealth]);

  function applySampleProfile() {
    setIncludeProfile(true);
    setCgpa(SAMPLE_PROFILE.cgpa);
    setBranch(SAMPLE_PROFILE.branch);
    setActiveBacklogs(SAMPLE_PROFILE.activeBacklogs);
    setError("");
  }

  function applyEligibilityPreset() {
    setGoal(SAMPLE_GOALS.eligibility);
    applySampleProfile();
  }

  function applyOverviewPreset() {
    setGoal(SAMPLE_GOALS.overview);
    setIncludeProfile(false);
    setError("");
  }

  function validateForm() {
    const trimmedGoal = goal.trim();
    if (trimmedGoal.length < 3) {
      return "Please enter a goal with at least 3 characters.";
    }

    const parsedIterations = Number(maxIterations);
    if (
      !Number.isInteger(parsedIterations) ||
      parsedIterations < 1 ||
      parsedIterations > 20
    ) {
      return "Maximum iterations must be a whole number between 1 and 20.";
    }

    if (includeProfile) {
      if (String(cgpa).trim() === "") {
        return "Please enter the student's CGPA (0.0 to 10.0) or uncheck 'Include student profile'.";
      }
      const parsedCgpa = Number(cgpa);
      if (Number.isNaN(parsedCgpa) || parsedCgpa < 0 || parsedCgpa > 10) {
        return "Student CGPA must be a number between 0.0 and 10.0.";
      }

      if (branch.trim().length < 1) {
        return "Please enter the student's academic branch (e.g., Electrical Engineering or EE).";
      }

      if (String(activeBacklogs).trim() === "") {
        return "Please enter the student's active backlog count (0 or greater).";
      }
      const parsedBacklogs = Number(activeBacklogs);
      if (!Number.isInteger(parsedBacklogs) || parsedBacklogs < 0) {
        return "Active backlogs must be a whole number (0 or greater).";
      }
    }

    return "";
  }

  async function handleSubmit(event) {
    event.preventDefault();

    const validationError = validateForm();
    if (validationError) {
      setError(validationError);
      return;
    }

    setLoading(true);
    setError("");
    setDetailError("");
    setResult(null);
    setSelectedRun(null);

    const payload = {
      goal: goal.trim(),
      max_iterations: Number(maxIterations),
    };

    if (includeProfile) {
      payload.student_profile = {
        cgpa: Number(cgpa),
        branch: branch.trim(),
        active_backlogs: Number(activeBacklogs),
      };
    }

    try {
      const data = await runAgentGoal(payload);
      setResult({
        ...data,
        student_profile: payload.student_profile ?? null,
      });
      await loadHistory();
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function openRun(runId) {
    setDetailError("");
    setError("");
    setDetailLoading(true);

    try {
      const data = await fetchAgentRunDetail(runId);
      setResult(null);
      setSelectedRun(data);
      resultSectionRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    } catch (err) {
      setDetailError(`Could not load run ${runId}: ${err.message}`);
    } finally {
      setDetailLoading(false);
    }
  }

  const activeResult = selectedRun || result;
  const eligibilityData = extractToolPayload(activeResult, "check_eligibility");
  const overviewData = extractToolPayload(
    activeResult,
    "get_placement_overview"
  );

  return (
    <main className="min-h-screen bg-[#080d1a] text-slate-100">
      <header className="border-b border-slate-800/80 bg-[#0b1222]">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-4 sm:px-8 sm:py-5">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-indigo-500 text-lg font-black text-white shadow-lg shadow-indigo-500/20 sm:h-11 sm:w-11 sm:text-xl">
              P
            </div>
            <div>
              <h1 className="text-lg font-extrabold tracking-tight text-white sm:text-xl">
                PlacementPilot
              </h1>
              <p className="text-[11px] text-slate-400 sm:text-xs">
                AI-powered campus placement operations
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 sm:gap-3">
            <nav
              aria-label="Workspace navigation"
              className="flex flex-wrap rounded-xl border border-slate-800 bg-[#0a1221] p-1"
            >
              <button
                type="button"
                onClick={() => setActiveTab("dashboard")}
                className={`rounded-lg px-3 py-1.5 text-xs font-bold transition sm:px-3.5 ${
                  activeTab === "dashboard"
                    ? "bg-indigo-500 text-white shadow"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                Dashboard
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("chat")}
                className={`rounded-lg px-3 py-1.5 text-xs font-bold transition sm:px-3.5 ${
                  activeTab === "chat"
                    ? "bg-indigo-500 text-white shadow"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                Placement Chat
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("notices")}
                className={`rounded-lg px-3 py-1.5 text-xs font-bold transition sm:px-3.5 ${
                  activeTab === "notices"
                    ? "bg-indigo-500 text-white shadow"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                Notice Intelligence
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("opportunities")}
                className={`rounded-lg px-3 py-1.5 text-xs font-bold transition sm:px-3.5 ${
                  activeTab === "opportunities"
                    ? "bg-indigo-500 text-white shadow"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                Opportunities & History
              </button>
              <button
                type="button"
                onClick={() => {
                  setActiveTab("runs");
                  loadHistory();
                }}
                className={`rounded-lg px-3 py-1.5 text-xs font-bold transition sm:px-3.5 ${
                  activeTab === "runs"
                    ? "bg-indigo-500 text-white shadow"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                Run Inspector
              </button>
            </nav>

            {authIdentity && (
              <div className="flex items-center gap-2">
                <span className="hidden rounded-full border border-slate-700 bg-[#0a1221] px-3 py-1.5 text-[11px] font-semibold text-slate-300 md:inline-flex">
                  {authIdentity.user?.full_name} · {authIdentity.institution?.institution_code}
                </span>
                {onLogout && (
                  <button
                    type="button"
                    onClick={onLogout}
                    className="rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-1.5 text-xs font-bold text-red-200 hover:bg-red-500/20"
                  >
                    Sign Out
                  </button>
                )}
              </div>
            )}

            <button
              type="button"
              onClick={() => checkBackendHealth({ showChecking: true })}
              title="Click to re-check backend connectivity"
              className={`flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-medium transition sm:py-2 ${
                healthStatus === "online"
                  ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/15"
                  : healthStatus === "offline"
                  ? "border-red-500/25 bg-red-500/10 text-red-300 hover:bg-red-500/15"
                  : "border-slate-700 bg-slate-800/60 text-slate-300"
              }`}
            >
              <span
                className={`h-2 w-2 rounded-full ${
                  healthStatus === "online"
                    ? "bg-emerald-400"
                    : healthStatus === "offline"
                    ? "bg-red-400"
                    : "animate-pulse bg-amber-400"
                }`}
              />
              {healthStatus === "online"
                ? "Backend online"
                : healthStatus === "offline"
                ? "Backend unreachable · Retry"
                : "Checking backend..."}
            </button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-7xl px-5 py-7 sm:px-8">
        {activeTab === "dashboard" ? (
          <Suspense fallback={<TabFallback />}>
            <StudentDashboard
              authIdentity={authIdentity}
              onNavigateTab={setActiveTab}
            />
          </Suspense>
        ) : activeTab === "chat" ? (
          <Suspense fallback={<TabFallback />}>
            <ChatWorkspace />
          </Suspense>
        ) : activeTab === "notices" ? (
          <Suspense fallback={<TabFallback />}>
            <NoticeIntelligenceHub />
          </Suspense>
        ) : activeTab === "opportunities" ? (
          <Suspense fallback={<TabFallback />}>
            <OpportunitiesHub />
          </Suspense>
        ) : (
          <>
        <section className="mb-8">
          <p className="text-sm font-semibold text-indigo-400">
            YOUR PLACEMENT WORKSPACE
          </p>
          <h2 className="mt-2 text-3xl font-extrabold tracking-tight text-white sm:text-4xl">
            Turn placement goals into verifiable action.
          </h2>
          <p className="mt-3 max-w-2xl text-sm leading-6 text-slate-400 sm:text-base">
            Submit a placement goal and student profile. PlacementPilot plans
            tool execution, evaluates eligibility deterministically in Python,
            records every observation, and persists run history in PostgreSQL.
          </p>
        </section>

        <div className="grid gap-6 lg:grid-cols-[1.2fr_0.8fr]">
          <section className="rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-7">
            <SectionTitle
              eyebrow="Agent workspace"
              title="What would you like to accomplish?"
              description="Enter a placement goal or load a sample scenario to test the agent."
            />

            <div className="mb-5 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={applyEligibilityPreset}
                className="rounded-lg border border-indigo-500/30 bg-indigo-500/10 px-3 py-1.5 text-xs font-semibold text-indigo-300 transition hover:bg-indigo-500/20"
              >
                Try sample: Eligibility check
              </button>
              <button
                type="button"
                onClick={applyOverviewPreset}
                className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-1.5 text-xs font-semibold text-slate-300 transition hover:border-indigo-400 hover:text-white"
              >
                Try sample: Placement overview
              </button>
            </div>

            <form onSubmit={handleSubmit} noValidate>
              <label
                htmlFor="goal"
                className="mb-2 block text-sm font-semibold text-slate-200"
              >
                Your goal
              </label>

              <textarea
                id="goal"
                rows={4}
                value={goal}
                onChange={(event) => setGoal(event.target.value)}
                placeholder="Example: Check whether a student is eligible for the sample placement opportunity"
                className="w-full resize-y rounded-xl border border-slate-700 bg-[#0a1221] p-4 text-sm leading-6 text-white outline-none transition placeholder:text-slate-600 focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/20"
                required
                minLength={3}
              />

              <div className="mt-5 rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label className="flex cursor-pointer items-center gap-2.5 text-sm font-semibold text-slate-200">
                    <input
                      type="checkbox"
                      checked={includeProfile}
                      onChange={(event) =>
                        setIncludeProfile(event.target.checked)
                      }
                      className="h-4 w-4 rounded border-slate-600 bg-slate-900 accent-indigo-500"
                    />
                    Include student profile
                    <span className="text-xs font-normal text-slate-400">
                      (required for eligibility checks)
                    </span>
                  </label>

                  <button
                    type="button"
                    onClick={applySampleProfile}
                    className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-semibold text-emerald-300 transition hover:bg-emerald-500/20"
                  >
                    Quick-fill sample profile
                  </button>
                </div>

                {includeProfile && (
                  <div className="mt-4 grid gap-3 sm:grid-cols-3">
                    <div>
                      <label
                        htmlFor="student-cgpa"
                        className="mb-1.5 block text-xs font-semibold text-slate-300"
                      >
                        CGPA (0.0 – 10.0)
                      </label>
                      <input
                        id="student-cgpa"
                        type="number"
                        step="0.01"
                        min="0"
                        max="10"
                        value={cgpa}
                        onChange={(event) => setCgpa(event.target.value)}
                        placeholder="8.29"
                        className="w-full rounded-lg border border-slate-700 bg-[#101a2d] px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
                      />
                    </div>

                    <div>
                      <label
                        htmlFor="student-branch"
                        className="mb-1.5 block text-xs font-semibold text-slate-300"
                      >
                        Branch (e.g., EE, CSE)
                      </label>
                      <input
                        id="student-branch"
                        type="text"
                        value={branch}
                        onChange={(event) => setBranch(event.target.value)}
                        placeholder="Electrical Engineering"
                        className="w-full rounded-lg border border-slate-700 bg-[#101a2d] px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
                      />
                    </div>

                    <div>
                      <label
                        htmlFor="student-backlogs"
                        className="mb-1.5 block text-xs font-semibold text-slate-300"
                      >
                        Active backlogs
                      </label>
                      <input
                        id="student-backlogs"
                        type="number"
                        step="1"
                        min="0"
                        value={activeBacklogs}
                        onChange={(event) =>
                          setActiveBacklogs(event.target.value)
                        }
                        placeholder="0"
                        className="w-full rounded-lg border border-slate-700 bg-[#101a2d] px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
                      />
                    </div>
                  </div>
                )}
              </div>

              <div className="mt-5 flex flex-wrap items-end justify-between gap-4">
                <div>
                  <label
                    htmlFor="iterations"
                    className="mb-2 block text-sm font-semibold text-slate-300"
                  >
                    Maximum agent iterations
                  </label>
                  <select
                    id="iterations"
                    value={maxIterations}
                    onChange={(event) =>
                      setMaxIterations(Number(event.target.value))
                    }
                    className="rounded-lg border border-slate-700 bg-[#0a1221] px-4 py-2.5 text-sm text-white outline-none focus:border-indigo-500"
                  >
                    {[1, 3, 5, 10, 15, 20].map((number) => (
                      <option key={number} value={number}>
                        {number} {number === 1 ? "iteration" : "iterations"}
                      </option>
                    ))}
                  </select>
                </div>

                <button
                  type="submit"
                  disabled={loading}
                  className="rounded-xl bg-indigo-500 px-6 py-3 text-sm font-bold text-white shadow-lg shadow-indigo-500/20 transition hover:bg-indigo-400 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {loading ? "Agent working..." : "Run PlacementPilot →"}
                </button>
              </div>
            </form>

            {error && (
              <div
                role="alert"
                className="mt-5 rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-300"
              >
                {error}
              </div>
            )}

            {loading && (
              <div className="mt-5 rounded-xl border border-indigo-500/20 bg-indigo-500/5 p-4">
                <div className="flex items-center gap-3">
                  <div className="h-5 w-5 animate-spin rounded-full border-2 border-indigo-400 border-t-transparent" />
                  <p className="text-sm text-indigo-200">
                    Your agent is planning, invoking tools, and recording
                    observations...
                  </p>
                </div>
              </div>
            )}
          </section>

          <section className="rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-7">
            <SectionTitle
              eyebrow="How it works"
              title="Controlled agent loop"
              description="Python owns validation, tool authorization, and eligibility math."
            />

            <div className="space-y-5">
              {[
                [
                  "01",
                  "Validate goal & profile",
                  "Validate student CGPA, branch, backlogs, and iteration limits.",
                ],
                [
                  "02",
                  "Plan or select tools",
                  "Groq LLM (or deterministic fallback) proposes a registered tool.",
                ],
                [
                  "03",
                  "Execute & observe",
                  "StepExecutor runs deterministic Python tools and records observations.",
                ],
                [
                  "04",
                  "Explain & persist",
                  "Return sanitized evidence and persist the full run in PostgreSQL.",
                ],
              ].map(([number, title, description]) => (
                <div key={number} className="flex gap-4">
                  <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-indigo-500/20 bg-indigo-500/10 text-sm font-bold text-indigo-300">
                    {number}
                  </div>
                  <div>
                    <h3 className="text-sm font-bold text-white">{title}</h3>
                    <p className="mt-1 text-xs leading-5 text-slate-400">
                      {description}
                    </p>
                  </div>
                </div>
              ))}
            </div>

            <div className="mt-7 rounded-xl border border-slate-700/80 bg-[#0a1221] p-4">
              <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                Architecture
              </p>
              <p className="mt-2 text-sm font-medium text-slate-300">
                React · FastAPI · Custom Agent Engine · Groq · PostgreSQL
              </p>
            </div>
          </section>
        </div>

        <div ref={resultSectionRef}>
          {detailLoading && (
            <div className="mt-7 rounded-2xl border border-indigo-500/20 bg-[#101a2d] p-6">
              <div className="flex items-center gap-3">
                <div className="h-5 w-5 animate-spin rounded-full border-2 border-indigo-400 border-t-transparent" />
                <p className="text-sm text-indigo-200">
                  Loading saved agent run details from PostgreSQL...
                </p>
              </div>
            </div>
          )}

          {detailError && (
            <div
              role="alert"
              className="mt-7 rounded-2xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-300"
            >
              {detailError}
            </div>
          )}

          {!detailLoading && activeResult && (
            <section className="mt-7 rounded-2xl border border-indigo-500/20 bg-[#101a2d] p-5 shadow-xl sm:p-7">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-400">
                    Execution result
                  </p>
                  <h2 className="mt-2 text-xl font-bold text-white">
                    {selectedRun ? "Saved agent run" : "Latest agent run"}
                  </h2>
                  {activeResult.created_at && (
                    <p className="mt-1 text-xs text-slate-400">
                      Saved: {formatDate(activeResult.created_at)}
                    </p>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {activeResult.error_code && (
                    <span className="rounded-full border border-red-500/30 bg-red-500/10 px-3 py-1 font-mono text-xs font-semibold text-red-300">
                      {activeResult.error_code}
                    </span>
                  )}
                  <StatusBadge status={activeResult.status} />
                </div>
              </div>

              {(activeResult.status === "failed" ||
                (Array.isArray(activeResult.errors) &&
                  activeResult.errors.length > 0)) && (
                <div
                  role="alert"
                  className="mt-5 rounded-xl border border-red-500/30 bg-red-500/10 p-4"
                >
                  <p className="text-xs font-bold uppercase tracking-wider text-red-300">
                    Execution Error
                    {activeResult.error_code
                      ? ` · ${activeResult.error_code}`
                      : ""}
                  </p>
                  <ul className="mt-2 space-y-1 text-sm text-red-200">
                    {activeResult.errors?.length > 0 ? (
                      activeResult.errors.map((errMsg, idx) => (
                        <li key={idx}>{errMsg}</li>
                      ))
                    ) : (
                      <li>
                        The agent could not complete the requested operation.
                      </li>
                    )}
                  </ul>
                </div>
              )}

              <div className="mt-5 grid gap-4 md:grid-cols-2">
                <div className="rounded-xl bg-[#0a1221] p-4">
                  <p className="text-xs font-semibold uppercase text-slate-500">
                    Goal
                  </p>
                  <p className="mt-2 text-sm leading-6 text-slate-200">
                    {activeResult.goal}
                  </p>
                </div>

                <div className="rounded-xl bg-[#0a1221] p-4">
                  <p className="text-xs font-semibold uppercase text-slate-500">
                    Student profile
                  </p>
                  {activeResult.student_profile ? (
                    <div className="mt-2 flex flex-wrap gap-3 text-xs text-slate-200">
                      <span className="rounded-lg border border-slate-800 bg-[#101a2d] px-2.5 py-1.5">
                        CGPA:{" "}
                        <strong className="text-white">
                          {activeResult.student_profile.cgpa}
                        </strong>
                      </span>
                      <span className="rounded-lg border border-slate-800 bg-[#101a2d] px-2.5 py-1.5">
                        Branch:{" "}
                        <strong className="text-white">
                          {activeResult.student_profile.branch}
                        </strong>
                      </span>
                      <span className="rounded-lg border border-slate-800 bg-[#101a2d] px-2.5 py-1.5">
                        Active Backlogs:{" "}
                        <strong className="text-white">
                          {activeResult.student_profile.active_backlogs}
                        </strong>
                      </span>
                    </div>
                  ) : (
                    <p className="mt-2 text-xs text-slate-500">
                      No student profile supplied for this run.
                    </p>
                  )}
                </div>
              </div>

              <div className="mt-5 grid gap-3 sm:grid-cols-4">
                <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                  <p className="text-xs text-slate-500">Iterations</p>
                  <p className="mt-1 text-xl font-bold text-white">
                    {activeResult.iteration_count}
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                  <p className="text-xs text-slate-500">Total duration</p>
                  <p className="mt-1 text-xl font-bold text-white">
                    {activeResult.observability?.total_duration_ms !== undefined &&
                    activeResult.observability?.total_duration_ms !== null
                      ? `${Math.round(activeResult.observability.total_duration_ms)} ms`
                      : "—"}
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                  <p className="text-xs text-slate-500">LLM calls</p>
                  <p className="mt-1 text-xl font-bold text-white">
                    {activeResult.observability?.llm_call_count ?? 0}
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                  <p className="text-xs text-slate-500">Tokens (in / out)</p>
                  <p className="mt-1 text-sm font-bold text-white">
                    {activeResult.observability?.total_tokens > 0
                      ? `${activeResult.observability.prompt_tokens ?? 0} / ${activeResult.observability.completion_tokens ?? 0}`
                      : "0 / 0"}
                  </p>
                </div>
              </div>

              {activeResult.observability && (
                <div className="mt-4 rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
                      Run Observability & Telemetry
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      {activeResult.observability.execution_mode && (
                        <span className="rounded-full border border-indigo-500/30 bg-indigo-500/10 px-2.5 py-0.5 font-mono text-[11px] text-indigo-300">
                          {activeResult.observability.execution_mode}
                        </span>
                      )}
                      {activeResult.observability.deterministic_fallback_used && (
                        <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-0.5 text-[11px] font-semibold text-amber-300">
                          Deterministic fallback used
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="mt-3 grid gap-2.5 text-xs sm:grid-cols-2 lg:grid-cols-3">
                    <div>
                      <span className="text-slate-500">Provider / Model:</span>{" "}
                      <span className="font-mono text-slate-200">
                        {activeResult.observability.provider || "—"} /{" "}
                        {activeResult.observability.model || "—"}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-500">User Intent:</span>{" "}
                      <span className="font-mono text-slate-200">
                        {activeResult.observability.user_intent || "—"}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-500">Error Class:</span>{" "}
                      <span className="font-mono text-slate-200">
                        {activeResult.observability.error_classification || "none"}
                      </span>
                    </div>
                    {activeResult.observability.conversation_id && (
                      <div className="sm:col-span-2 lg:col-span-3">
                        <span className="text-slate-500">Conversation ID:</span>{" "}
                        <span className="break-all font-mono text-slate-300">
                          {activeResult.observability.conversation_id}
                        </span>
                      </div>
                    )}
                  </div>

                  {Array.isArray(activeResult.observability.selected_tools) &&
                    activeResult.observability.selected_tools.length > 0 && (
                      <div className="mt-3 flex flex-wrap items-center gap-1.5">
                        <span className="text-[11px] text-slate-500">Selected tools:</span>
                        {activeResult.observability.selected_tools.map((tname) => (
                          <span
                            key={tname}
                            className="rounded border border-slate-700 bg-[#101a2d] px-2 py-0.5 font-mono text-[11px] text-indigo-300"
                          >
                            {tname}
                          </span>
                        ))}
                      </div>
                    )}
                </div>
              )}

              <div className="mt-5">
                <h3 className="text-sm font-bold text-white">Agent response</h3>
                <p className="mt-2 whitespace-pre-wrap rounded-xl border border-slate-800 bg-[#0a1221] p-4 text-sm leading-7 text-slate-300">
                  {activeResult.final_response || "No response was returned."}
                </p>
              </div>

              <EligibilityEvidenceCard eligibility={eligibilityData} />
              <OpportunityOverviewCard overview={overviewData} />

              {Array.isArray(activeResult.plan) &&
                activeResult.plan.length > 0 && (
                  <div className="mt-6">
                    <h3 className="mb-3 text-sm font-bold text-white">
                      Execution plan
                    </h3>
                    <div className="space-y-2">
                      {activeResult.plan.map((step, index) => (
                        <div
                          key={step.step_id ?? index}
                          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-[#0a1221] p-3.5"
                        >
                          <div>
                            <p className="text-sm font-medium text-slate-200">
                              {step.step_id ?? index + 1}.{" "}
                              {step.purpose || step.tool_name}
                            </p>
                            <p className="mt-1 font-mono text-xs text-slate-500">
                              tool: {step.tool_name}
                            </p>
                          </div>
                          <StatusBadge status={step.status} />
                        </div>
                      ))}
                    </div>
                  </div>
                )}

              {Array.isArray(activeResult.execution_trace) &&
                activeResult.execution_trace.length > 0 && (
                  <div className="mt-6">
                    <h3 className="mb-3 text-sm font-bold text-white">
                      Execution trace
                    </h3>
                    <div className="space-y-2.5">
                      {activeResult.execution_trace.map((entry, index) => (
                        <div
                          key={`${entry.step_number ?? index}-${entry.tool_name ?? "step"}`}
                          className="rounded-lg border border-slate-800 bg-[#0a1221] p-3.5"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-xs text-slate-300">
                                Step {entry.step_number ?? index + 1}
                                {entry.iteration
                                  ? ` · Iter ${entry.iteration}`
                                  : ""}
                              </span>
                              {entry.decision_action && (
                                <span className="rounded border border-indigo-500/30 bg-indigo-500/10 px-2 py-0.5 font-mono text-xs text-indigo-300">
                                  {entry.decision_action}
                                </span>
                              )}
                              <span className="font-mono text-xs font-semibold text-white">
                                {entry.tool_name || "final_answer"}
                              </span>
                              {typeof entry.duration_ms === "number" && (
                                <span className="rounded border border-slate-700 bg-[#101a2d] px-2 py-0.5 font-mono text-[11px] text-slate-400">
                                  {Math.round(entry.duration_ms)} ms
                                </span>
                              )}
                            </div>
                            <StatusBadge status={entry.status} />
                          </div>

                          {entry.error && (
                            <p className="mt-2 text-xs text-red-300">
                              Error: {entry.error}
                            </p>
                          )}

                          {entry.result && (
                            <details className="mt-2">
                              <summary className="cursor-pointer text-xs font-medium text-indigo-300 hover:text-indigo-200">
                                View structured tool result
                              </summary>
                              <pre className="mt-2 overflow-x-auto rounded-lg border border-slate-800 bg-[#080d1a] p-3 font-mono text-xs text-slate-300">
                                {JSON.stringify(entry.result, null, 2)}
                              </pre>
                            </details>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

              {Array.isArray(activeResult.observations) &&
                activeResult.observations.length > 0 && (
                  <div className="mt-6">
                    <h3 className="mb-3 text-sm font-bold text-white">
                      Agent observations
                    </h3>
                    <div className="space-y-2.5">
                      {activeResult.observations.map((obs, index) => (
                        <div
                          key={`${obs.step_number ?? index}-${obs.tool_name ?? "obs"}`}
                          className="rounded-lg border border-slate-800 bg-[#0a1221] p-3.5"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <p className="text-sm font-semibold text-slate-200">
                              Step {obs.step_number ?? index + 1} ·{" "}
                              <span className="font-mono text-xs text-indigo-300">
                                {obs.tool_name}
                              </span>
                            </p>
                            <StatusBadge
                              status={obs.success ? "success" : "failed"}
                            />
                          </div>
                          <p className="mt-1.5 text-xs leading-5 text-slate-300">
                            {obs.summary}
                          </p>
                          {obs.error && (
                            <p className="mt-1 text-xs text-red-300">
                              Error: {obs.error}
                            </p>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

              <p className="mt-6 break-all font-mono text-xs text-slate-500">
                Run ID: {activeResult.run_id}
              </p>
            </section>
          )}
        </div>

        <section className="mt-8 rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-7">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <SectionTitle
              eyebrow="PostgreSQL"
              title="Agent run history"
              description="Previously executed goals saved in your database."
            />

            <button
              type="button"
              onClick={loadHistory}
              disabled={historyLoading}
              className="rounded-lg border border-slate-700 px-4 py-2 text-xs font-semibold text-slate-300 transition hover:border-indigo-400 hover:text-white disabled:opacity-50"
            >
              {historyLoading ? "Refreshing..." : "↻ Refresh"}
            </button>
          </div>

          {historyError && (
            <p className="mb-4 rounded-lg border border-amber-500/20 bg-amber-500/10 p-3 text-sm text-amber-300">
              Could not load run history: {historyError}
            </p>
          )}

          {historyLoading ? (
            <p className="py-8 text-center text-sm text-slate-500">
              Loading previous runs...
            </p>
          ) : history.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-700 p-8 text-center">
              <p className="text-sm font-semibold text-slate-300">
                No saved runs yet
              </p>
              <p className="mt-2 text-xs text-slate-500">
                Submit your first goal to create an execution history.
              </p>
            </div>
          ) : (
            <div className="space-y-3">
              {history.map((run) => {
                const isSelected = activeResult?.run_id === run.run_id;
                return (
                  <button
                    key={run.run_id}
                    type="button"
                    onClick={() => openRun(run.run_id)}
                    className={`flex w-full flex-col justify-between gap-3 rounded-xl border bg-[#0a1221] p-4 text-left transition sm:flex-row sm:items-center ${
                      isSelected
                        ? "border-indigo-500 ring-1 ring-indigo-500/40"
                        : "border-slate-800 hover:border-indigo-500/50"
                    }`}
                  >
                    <div className="min-w-0">
                      <p className="line-clamp-2 text-sm font-semibold text-slate-200">
                        {run.goal}
                      </p>
                      <p className="mt-2 text-xs text-slate-500">
                        {formatDate(run.created_at)} · {run.iteration_count}/
                        {run.max_iterations} iterations
                        {run.observability?.execution_mode
                          ? ` · ${run.observability.execution_mode}`
                          : ""}
                        {typeof run.observability?.total_duration_ms === "number"
                          ? ` · ${Math.round(run.observability.total_duration_ms)} ms`
                          : ""}
                        {run.error_code ? ` · ${run.error_code}` : ""}
                      </p>
                    </div>
                    <div className="flex shrink-0 items-center gap-3">
                      <StatusBadge status={run.status} />
                      <span className="text-xs text-indigo-300">
                        {isSelected ? "Viewing" : "View →"}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </section>
          </>
        )}

        <footer className="py-8 text-center text-xs text-slate-600">
          PlacementPilot · AI-powered campus placement operations
        </footer>
      </div>
    </main>
  );
}
