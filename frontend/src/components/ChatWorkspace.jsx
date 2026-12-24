import { useCallback, useEffect, useRef, useState } from "react";
import {
  deleteConversation,
  fetchConversation,
  fetchStudentProfile,
  isAbortError,
  listConversations,
  saveStudentProfile,
  sendChatMessage,
} from "../services/agentApi.js";
import EligibilityCard from "./EligibilityCard.jsx";
import JobCard from "./JobCard.jsx";

const STARTER_PROMPTS = [
  "Find SDE internships in India for 2027 graduates",
  "Is Amazon hiring SDE interns in India?",
  "Show me the current placement status",
  "Show my application status",
  "Check whether I am eligible for the sample placement opportunity",
];

const FOLLOWUP_PROMPTS = [
  "Which of these offer a monthly stipend above ₹30,000?",
  "Which of these accept Electrical Engineering students?",
  "Compare the opportunities found earlier",
  "Save the second opportunity",
  "Show my saved opportunities",
];

const ACTIVE_CONV_STORAGE_KEY = "placementpilot_active_conversation_id";

const SAMPLE_PROFILE = {
  full_name: "",
  cgpa: "8.29",
  branch: "Electrical Engineering",
  degree: "B.Tech",
  graduation_year: "2027",
  active_backlogs: "0",
};

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString();
}

function ApplicationList({ applications }) {
  if (!Array.isArray(applications) || applications.length === 0) return null;

  return (
    <div className="mt-3 rounded-xl border border-slate-800 bg-[#0a1221] p-4">
      <p className="text-[11px] font-bold uppercase tracking-[0.18em] text-indigo-400">
        Tracked Applications ({applications.length})
      </p>
      <div className="mt-2.5 space-y-2">
        {applications.map((item, idx) => (
          <div
            key={item.id ?? idx}
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#101a2d] px-3 py-2.5"
          >
            <div>
              <p className="text-xs font-bold text-white">
                {item.company} — {item.role}
              </p>
              <p className="mt-0.5 text-[11px] text-slate-400">
                {item.deadline ? `Deadline: ${item.deadline}` : "No deadline set"}
                {item.notes ? ` · ${item.notes}` : ""}
              </p>
            </div>
            <span className="rounded-full border border-indigo-400/30 bg-indigo-500/10 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-300">
              {item.status}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

function PlacementStatusCard({ statusData }) {
  if (!statusData) return null;

  const statusEntries = Object.entries(statusData.applications_by_status || {});

  return (
    <div className="mt-3 rounded-xl border border-slate-800 bg-[#0a1221] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] font-bold uppercase tracking-[0.18em] text-indigo-400">
          Live PostgreSQL Placement Status
        </p>
        <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-[10px] font-semibold text-emerald-300">
          Database Verified
        </span>
      </div>

      <div className="mt-3 grid gap-2.5 sm:grid-cols-2">
        <div className="rounded-lg border border-slate-800 bg-[#101a2d] p-3">
          <p className="text-[11px] text-slate-400">Saved Opportunities</p>
          <p className="mt-1 text-lg font-bold text-white">
            {statusData.saved_opportunities_count ?? 0}
          </p>
        </div>
        <div className="rounded-lg border border-slate-800 bg-[#101a2d] p-3">
          <p className="text-[11px] text-slate-400">Tracked Applications</p>
          <p className="mt-1 text-lg font-bold text-white">
            {statusData.total_applications ?? 0}
          </p>
        </div>
      </div>

      {statusEntries.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2">
          {statusEntries.map(([st, count]) => (
            <span
              key={st}
              className="rounded-md border border-slate-700 bg-[#101a2d] px-2.5 py-1 text-xs text-slate-200"
            >
              {st}: <strong>{count}</strong>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

export default function ChatWorkspace() {
  const [conversations, setConversations] = useState([]);
  const [activeConversationId, setActiveConversationId] = useState(null);
  const [messages, setMessages] = useState([]);

  const [input, setInput] = useState("");
  const [maxIterations, setMaxIterations] = useState(6);
  const [sending, setSending] = useState(false);
  const [loadingConv, setLoadingConv] = useState(false);
  const [deletingConvId, setDeletingConvId] = useState(null);
  const [chatError, setChatError] = useState("");
  const [saveToast, setSaveToast] = useState("");

  // Persistent student profile state
  const [profileOpen, setProfileOpen] = useState(false);
  const [profile, setProfile] = useState({
    full_name: "",
    cgpa: "",
    branch: "",
    degree: "",
    graduation_year: "",
    active_backlogs: "0",
  });
  const [profileSaving, setProfileSaving] = useState(false);
  const [profileMessage, setProfileMessage] = useState("");
  const [profileError, setProfileError] = useState("");

  const messagesEndRef = useRef(null);
  const convAbortRef = useRef(null);

  const refreshConversations = useCallback(async ({ signal } = {}) => {
    try {
      const list = await listConversations(25, { signal });
      if (signal?.aborted) return;
      setConversations(Array.isArray(list) ? list : []);
    } catch (err) {
      if (isAbortError(err)) return;
      // Non-blocking sidebar error; chat remains usable
    }
  }, []);

  useEffect(() => {
    const mountController = new AbortController();
    refreshConversations({ signal: mountController.signal });
    try {
      const savedConvId = window.localStorage.getItem(ACTIVE_CONV_STORAGE_KEY);
      if (savedConvId) {
        if (convAbortRef.current) convAbortRef.current.abort();
        const convController = new AbortController();
        convAbortRef.current = convController;
        setLoadingConv(true);
        fetchConversation(savedConvId, { signal: convController.signal })
          .then((detail) => {
            if (convAbortRef.current !== convController) return;
            setActiveConversationId(detail.conversation_id);
            setMessages(Array.isArray(detail.messages) ? detail.messages : []);
          })
          .catch((err) => {
            if (isAbortError(err)) return;
            try {
              window.localStorage.removeItem(ACTIVE_CONV_STORAGE_KEY);
            } catch {
              // ignore storage errors
            }
          })
          .finally(() => {
            if (convAbortRef.current === convController) {
              setLoadingConv(false);
            }
          });
      }
    } catch {
      // Ignore storage access restrictions
    }
    fetchStudentProfile({ signal: mountController.signal })
      .then((saved) => {
        if (mountController.signal.aborted) return;
        if (saved) {
          setProfile({
            full_name: saved.full_name || "",
            cgpa: saved.cgpa !== undefined ? String(saved.cgpa) : "",
            branch: saved.branch || "",
            degree: saved.degree || "",
            graduation_year: saved.graduation_year
              ? String(saved.graduation_year)
              : "",
            active_backlogs:
              saved.active_backlogs !== undefined
                ? String(saved.active_backlogs)
                : "0",
          });
        }
      })
      .catch(() => {});
    return () => {
      mountController.abort();
      if (convAbortRef.current) convAbortRef.current.abort();
    };
  }, [refreshConversations]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  function buildOptionalProfilePayload() {
    const hasCgpa = String(profile.cgpa).trim() !== "";
    const hasBranch = profile.branch.trim() !== "";
    if (!hasCgpa || !hasBranch) return undefined;

    const cgpaNum = Number(profile.cgpa);
    const backlogsNum = Number(profile.active_backlogs || 0);
    if (
      Number.isNaN(cgpaNum) ||
      cgpaNum < 0 ||
      cgpaNum > 10 ||
      !Number.isInteger(backlogsNum) ||
      backlogsNum < 0
    ) {
      return undefined;
    }

    const payload = {
      cgpa: cgpaNum,
      branch: profile.branch.trim(),
      active_backlogs: backlogsNum,
    };
    if (profile.degree.trim()) payload.degree = profile.degree.trim();
    if (String(profile.graduation_year).trim()) {
      const yearNum = Number(profile.graduation_year);
      if (Number.isInteger(yearNum) && yearNum >= 2020 && yearNum <= 2035) {
        payload.graduation_year = yearNum;
      }
    }
    return payload;
  }

  async function handleSaveProfile(event) {
    event.preventDefault();
    setProfileError("");
    setProfileMessage("");

    const cgpaNum = Number(profile.cgpa);
    const backlogsNum = Number(profile.active_backlogs || 0);
    if (
      String(profile.cgpa).trim() === "" ||
      Number.isNaN(cgpaNum) ||
      cgpaNum < 0 ||
      cgpaNum > 10
    ) {
      setProfileError("CGPA must be between 0.0 and 10.0.");
      return;
    }
    if (!profile.branch.trim()) {
      setProfileError("Academic branch is required (e.g., EE, CSE).");
      return;
    }
    if (!Number.isInteger(backlogsNum) || backlogsNum < 0) {
      setProfileError("Active backlogs must be a whole number >= 0.");
      return;
    }

    const body = {
      cgpa: cgpaNum,
      branch: profile.branch.trim(),
      active_backlogs: backlogsNum,
    };
    if (profile.full_name.trim()) body.full_name = profile.full_name.trim();
    if (profile.degree.trim()) body.degree = profile.degree.trim();
    if (String(profile.graduation_year).trim()) {
      const gradYear = Number(profile.graduation_year);
      if (!Number.isInteger(gradYear) || gradYear < 2020 || gradYear > 2035) {
        setProfileError("Graduation year must be between 2020 and 2035.");
        return;
      }
      body.graduation_year = gradYear;
    }

    setProfileSaving(true);
    try {
      await saveStudentProfile(body);
      setProfileMessage("Profile saved to PostgreSQL.");
    } catch (err) {
      setProfileError(err.message);
    } finally {
      setProfileSaving(false);
    }
  }

  async function handleOpenConversation(conversationId) {
    if (convAbortRef.current) convAbortRef.current.abort();
    const controller = new AbortController();
    convAbortRef.current = controller;
    setLoadingConv(true);
    setChatError("");
    try {
      const detail = await fetchConversation(conversationId, {
        signal: controller.signal,
      });
      if (convAbortRef.current !== controller) return;
      setActiveConversationId(detail.conversation_id);
      try {
        window.localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, detail.conversation_id);
      } catch {
        // Ignore storage errors
      }
      setMessages(Array.isArray(detail.messages) ? detail.messages : []);
    } catch (err) {
      if (isAbortError(err) || convAbortRef.current !== controller) return;
      setChatError(err.message);
    } finally {
      if (convAbortRef.current === controller) {
        setLoadingConv(false);
      }
    }
  }

  async function handleDeleteConversation(conversationId, event) {
    event?.stopPropagation();
    if (deletingConvId === conversationId) return;
    setDeletingConvId(conversationId);
    try {
      await deleteConversation(conversationId);
      if (activeConversationId === conversationId) {
        if (convAbortRef.current) convAbortRef.current.abort();
        setActiveConversationId(null);
        setMessages([]);
        try {
          window.localStorage.removeItem(ACTIVE_CONV_STORAGE_KEY);
        } catch {
          // Ignore storage errors
        }
      }
      await refreshConversations();
    } catch (err) {
      setChatError(err.message);
    } finally {
      setDeletingConvId(null);
    }
  }

  function handleNewConversation() {
    if (convAbortRef.current) convAbortRef.current.abort();
    setLoadingConv(false);
    setActiveConversationId(null);
    setMessages([]);
    setChatError("");
    try {
      window.localStorage.removeItem(ACTIVE_CONV_STORAGE_KEY);
    } catch {
      // Ignore storage errors
    }
  }

  async function submitPrompt(promptText) {
    const trimmed = String(promptText ?? input).trim();
    if (!trimmed || sending) return;

    setChatError("");
    setSending(true);
    if (promptText === undefined) setInput("");

    const optimisticUserMsg = {
      id: `local-user-${Date.now()}`,
      role: "user",
      content: trimmed,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUserMsg]);

    const payload = {
      message: trimmed,
      max_iterations: Number(maxIterations),
    };
    if (activeConversationId) {
      payload.conversation_id = activeConversationId;
    }
    const inlineProfile = buildOptionalProfilePayload();
    if (inlineProfile) {
      payload.student_profile = inlineProfile;
    }

    try {
      const data = await sendChatMessage(payload);
      setActiveConversationId(data.conversation_id);
      try {
        window.localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, data.conversation_id);
      } catch {
        // Ignore storage errors
      }

      const assistantMsg = {
        id: `local-assistant-${Date.now()}`,
        role: "assistant",
        content: data.reply,
        run_id: data.run_id,
        created_at: data.created_at,
        structured_data: {
          status: data.status,
          error_code: data.error_code,
          errors: data.errors,
          iteration_count: data.iteration_count,
          tools_used: data.tools_used,
          jobs: data.jobs,
          jobs_retrieved_at: data.jobs_retrieved_at,
          eligibility: data.eligibility,
          applications: data.applications,
          saved_opportunities: data.saved_opportunities,
          placement_status: data.placement_status,
          observations: data.observations,
        },
      };
      setMessages((prev) => [...prev, assistantMsg]);
      if (
        Array.isArray(data.tools_used) &&
        data.tools_used.includes("save_opportunity") &&
        data.status === "completed"
      ) {
        const opp = data.saved_opportunities?.[0];
        setSaveToast(
          opp
            ? `Saved "${opp.title}" at ${opp.company} to PostgreSQL.`
            : "Opportunity saved to PostgreSQL."
        );
        setTimeout(() => setSaveToast(""), 4500);
      }
      await refreshConversations();
    } catch (err) {
      const rawMsg = String(err?.message || "");
      const safeMsg =
        !rawMsg || rawMsg.includes("Traceback") || rawMsg.length > 260
          ? "Could not complete your request right now. Please try again shortly."
          : rawMsg;
      setChatError(safeMsg);
    } finally {
      setSending(false);
    }
  }

  function handleKeyDown(event) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submitPrompt();
    }
  }

  const hasRecentJobs = messages.some(
    (m) =>
      m.role === "assistant" &&
      (Boolean(m.structured_data?.jobs?.length) ||
        Boolean(m.structured_data?.source_jobs?.length))
  );

  return (
    <div className="grid gap-6 lg:grid-cols-[310px_1fr]">
      {/* Sidebar: Conversations + Student Profile */}
      <aside className="flex min-w-0 flex-col gap-5">
        <div className="rounded-2xl border border-slate-800 bg-[#101a2d] p-4 shadow-xl">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
              Conversations
            </h2>
            <button
              type="button"
              onClick={handleNewConversation}
              className="rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-bold text-white transition hover:bg-indigo-400"
            >
              + New chat
            </button>
          </div>

          <div className="mt-3 max-h-64 space-y-1.5 overflow-y-auto pr-1">
            {conversations.length === 0 ? (
              <p className="py-4 text-center text-xs text-slate-500">
                No saved chats yet. Start asking about jobs or placements.
              </p>
            ) : (
              conversations.map((conv) => {
                const isActive = conv.conversation_id === activeConversationId;
                const isDeleting = deletingConvId === conv.conversation_id;
                return (
                  <div
                    key={conv.conversation_id}
                    className={`group flex items-center justify-between gap-2 rounded-lg border px-2 py-1.5 transition ${
                      isActive
                        ? "border-indigo-500 bg-indigo-500/15 text-white"
                        : "border-slate-800 bg-[#0a1221] text-slate-300 hover:border-slate-700"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => handleOpenConversation(conv.conversation_id)}
                      aria-current={isActive ? "true" : undefined}
                      className="min-w-0 flex-1 rounded px-1 py-0.5 text-left"
                    >
                      <p className="truncate text-xs font-semibold">
                        {conv.title}
                      </p>
                      <p className="mt-0.5 text-[10px] text-slate-500">
                        {conv.message_count} messages
                      </p>
                    </button>
                    <button
                      type="button"
                      disabled={isDeleting}
                      aria-label={`Delete conversation ${conv.title}`}
                      title="Delete conversation"
                      onClick={(e) =>
                        handleDeleteConversation(conv.conversation_id, e)
                      }
                      className="shrink-0 rounded px-1.5 py-0.5 text-xs text-slate-500 opacity-70 transition hover:bg-red-500/15 hover:text-red-300 group-hover:opacity-100 disabled:opacity-40"
                    >
                      {isDeleting ? "…" : "✕"}
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Persistent Student Profile Panel */}
        <div className="rounded-2xl border border-slate-800 bg-[#101a2d] p-4 shadow-xl">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
              Student Profile
            </h2>
            <button
              type="button"
              onClick={() => setProfileOpen((v) => !v)}
              className="text-xs font-semibold text-slate-400 hover:text-white"
            >
              {profileOpen ? "Hide" : "Edit"}
            </button>
          </div>

          {!profileOpen ? (
            <div className="mt-2.5 text-xs text-slate-300">
              {profile.cgpa && profile.branch ? (
                <div className="space-y-1 rounded-lg border border-slate-800 bg-[#0a1221] p-3">
                  <p>
                    <span className="text-slate-500">CGPA:</span>{" "}
                    <strong>{profile.cgpa}</strong> ·{" "}
                    <span className="text-slate-500">Backlogs:</span>{" "}
                    <strong>{profile.active_backlogs}</strong>
                  </p>
                  <p>
                    <span className="text-slate-500">Branch:</span>{" "}
                    <strong>{profile.branch}</strong>
                  </p>
                  {(profile.degree || profile.graduation_year) && (
                    <p>
                      <span className="text-slate-500">Program:</span>{" "}
                      {profile.degree || "Degree"}{" "}
                      {profile.graduation_year
                        ? `(Batch ${profile.graduation_year})`
                        : ""}
                    </p>
                  )}
                </div>
              ) : (
                <p className="text-slate-500">
                  Add your CGPA & branch so eligibility checks use your real
                  academic profile.
                </p>
              )}
              <button
                type="button"
                onClick={() => {
                  setProfile(SAMPLE_PROFILE);
                  setProfileOpen(true);
                }}
                className="mt-2.5 w-full rounded-lg border border-emerald-500/30 bg-emerald-500/10 py-1.5 text-xs font-semibold text-emerald-300 transition hover:bg-emerald-500/20"
              >
                Quick-fill sample profile
              </button>
            </div>
          ) : (
            <form onSubmit={handleSaveProfile} className="mt-3 space-y-2.5">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label
                    htmlFor="chat-prof-cgpa"
                    className="mb-1 block text-[11px] text-slate-400"
                  >
                    CGPA (0–10)
                  </label>
                  <input
                    id="chat-prof-cgpa"
                    type="number"
                    step="0.01"
                    min="0"
                    max="10"
                    value={profile.cgpa}
                    onChange={(e) =>
                      setProfile((p) => ({ ...p, cgpa: e.target.value }))
                    }
                    placeholder="8.29"
                    className="w-full rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
                  />
                </div>
                <div>
                  <label
                    htmlFor="chat-prof-backlogs"
                    className="mb-1 block text-[11px] text-slate-400"
                  >
                    Active backlogs
                  </label>
                  <input
                    id="chat-prof-backlogs"
                    type="number"
                    step="1"
                    min="0"
                    value={profile.active_backlogs}
                    onChange={(e) =>
                      setProfile((p) => ({
                        ...p,
                        active_backlogs: e.target.value,
                      }))
                    }
                    className="w-full rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
                  />
                </div>
              </div>

              <div>
                <label
                  htmlFor="chat-prof-branch"
                  className="mb-1 block text-[11px] text-slate-400"
                >
                  Branch (e.g., EE, CSE, ECE)
                </label>
                <input
                  id="chat-prof-branch"
                  type="text"
                  value={profile.branch}
                  onChange={(e) =>
                    setProfile((p) => ({ ...p, branch: e.target.value }))
                  }
                  placeholder="Electrical Engineering"
                  className="w-full rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
                />
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label
                    htmlFor="chat-prof-degree"
                    className="mb-1 block text-[11px] text-slate-400"
                  >
                    Degree
                  </label>
                  <input
                    id="chat-prof-degree"
                    type="text"
                    value={profile.degree}
                    onChange={(e) =>
                      setProfile((p) => ({ ...p, degree: e.target.value }))
                    }
                    placeholder="B.Tech"
                    className="w-full rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
                  />
                </div>
                <div>
                  <label
                    htmlFor="chat-prof-grad-year"
                    className="mb-1 block text-[11px] text-slate-400"
                  >
                    Grad year
                  </label>
                  <input
                    id="chat-prof-grad-year"
                    type="number"
                    min="2020"
                    max="2035"
                    value={profile.graduation_year}
                    onChange={(e) =>
                      setProfile((p) => ({
                        ...p,
                        graduation_year: e.target.value,
                      }))
                    }
                    placeholder="2027"
                    className="w-full rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
                  />
                </div>
              </div>

              {profileError && (
                <p className="text-[11px] text-red-300">{profileError}</p>
              )}
              {profileMessage && (
                <p className="text-[11px] text-emerald-300">{profileMessage}</p>
              )}

              <div className="flex gap-2">
                <button
                  type="submit"
                  disabled={profileSaving}
                  className="flex-1 rounded-lg bg-indigo-500 py-1.5 text-xs font-bold text-white hover:bg-indigo-400 disabled:opacity-50"
                >
                  {profileSaving ? "Saving..." : "Save Profile"}
                </button>
                <button
                  type="button"
                  onClick={() => setProfile(SAMPLE_PROFILE)}
                  className="rounded-lg border border-slate-700 px-2.5 py-1.5 text-xs text-slate-300 hover:border-emerald-400 hover:text-emerald-300"
                >
                  Sample
                </button>
              </div>
            </form>
          )}
        </div>
      </aside>

      {/* Main Conversational Chat Panel */}
      <section className="flex min-h-[520px] min-w-0 flex-col rounded-2xl border border-slate-800 bg-[#101a2d] shadow-xl lg:min-h-[680px]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-5 py-4">
          <div>
            <p className="text-[11px] font-bold uppercase tracking-[0.2em] text-indigo-400">
              PlacementPilot AI Assistant
            </p>
            <h2 className="mt-0.5 text-base font-bold text-white">
              Conversational Job & Placement Workspace
            </h2>
          </div>

          <div className="flex items-center gap-2">
            <select
              aria-label="Maximum iterations"
              value={maxIterations}
              onChange={(e) => setMaxIterations(Number(e.target.value))}
              className="rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-1.5 text-xs text-slate-200 outline-none focus:border-indigo-500"
            >
              {[3, 6, 10, 15].map((n) => (
                <option key={n} value={n}>
                  Max {n} steps
                </option>
              ))}
            </select>
            {messages.length > 0 && (
              <button
                type="button"
                onClick={handleNewConversation}
                className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-semibold text-slate-300 transition hover:border-red-400/50 hover:text-red-300"
              >
                Clear chat
              </button>
            )}
          </div>
        </div>

        {/* Message Stream */}
        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {loadingConv ? (
            <div className="flex items-center justify-center py-16 text-sm text-slate-400">
              Loading conversation...
            </div>
          ) : messages.length === 0 ? (
            <div className="mx-auto max-w-2xl py-8 text-center">
              <h3 className="text-xl font-bold text-white">
                Ask anything about internships, jobs, eligibility, or your
                applications.
              </h3>
              <p className="mt-2 text-sm text-slate-400">
                PlacementPilot searches live listings via Jooble, checks
                eligibility deterministically in Python, and tracks your saved
                opportunities and applications in PostgreSQL.
              </p>

              <div className="mt-6 grid gap-2.5 text-left sm:grid-cols-2">
                {STARTER_PROMPTS.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => submitPrompt(prompt)}
                    className="rounded-xl border border-slate-800 bg-[#0a1221] p-3.5 text-xs font-medium text-slate-200 transition hover:border-indigo-500/60 hover:bg-indigo-500/10 hover:text-white"
                  >
                    {prompt} →
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg) => {
              const isUser = msg.role === "user";
              const sd = msg.structured_data || {};
              const isFailed = sd.status === "failed";

              return (
                <div
                  key={msg.id}
                  className={`flex ${isUser ? "justify-end" : "justify-start"}`}
                >
                  <div
                    className={`max-w-[92%] rounded-2xl p-4 sm:max-w-[85%] ${
                      isUser
                        ? "bg-indigo-600 text-white"
                        : "border border-slate-800 bg-[#0d1627] text-slate-200"
                    }`}
                  >
                    <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                      <span
                        className={`font-bold uppercase tracking-wider ${
                          isUser ? "text-indigo-200" : "text-indigo-400"
                        }`}
                      >
                        {isUser ? "You" : "PlacementPilot"}
                      </span>
                      {msg.created_at && (
                        <span
                          className={
                            isUser ? "text-indigo-200/80" : "text-slate-500"
                          }
                        >
                          {formatTime(msg.created_at)}
                        </span>
                      )}
                    </div>

                    {!isUser && isFailed && (
                      <div className="mb-2.5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-300">
                        Execution failed
                        {sd.error_code ? ` (${sd.error_code})` : ""}
                      </div>
                    )}

                    {!isUser &&
                      !isFailed &&
                      Array.isArray(sd.errors) &&
                      sd.errors.length > 0 && (
                        <div className="mb-2.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                          {sd.errors[0]}
                        </div>
                      )}

                    <p className="whitespace-pre-wrap text-sm leading-6">
                      {msg.content}
                    </p>

                    {/* Tools executed indicator (sanitized — no internal reasoning) */}
                    {!isUser &&
                      Array.isArray(sd.tools_used) &&
                      sd.tools_used.length > 0 && (
                        <div className="mt-3 flex flex-wrap items-center gap-1.5">
                          <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                            Tools used:
                          </span>
                          {sd.tools_used.map((toolName) => (
                            <span
                              key={toolName}
                              className="rounded border border-slate-700 bg-[#0a1221] px-2 py-0.5 font-mono text-[10px] text-indigo-300"
                            >
                              {toolName}
                            </span>
                          ))}
                        </div>
                      )}

                    {/* Eligibility evaluation card */}
                    {!isUser && sd.eligibility && (
                      <EligibilityCard eligibility={sd.eligibility} />
                    )}

                    {/* Placement status summary */}
                    {!isUser && sd.placement_status && (
                      <PlacementStatusCard statusData={sd.placement_status} />
                    )}

                    {/* Tracked applications */}
                    {!isUser && (
                      <ApplicationList applications={sd.applications} />
                    )}

                    {/* Saved opportunities */}
                    {!isUser &&
                      Array.isArray(sd.saved_opportunities) &&
                      sd.saved_opportunities.length > 0 && (
                        <div className="mt-3">
                          <p className="mb-2 text-[11px] font-bold uppercase tracking-[0.18em] text-indigo-400">
                            Saved Opportunities ({sd.saved_opportunities.length})
                          </p>
                          <div className="grid gap-3 sm:grid-cols-2">
                            {sd.saved_opportunities.map((opp, idx) => (
                              <JobCard
                                key={opp.opportunity_key || opp.id || idx}
                                job={{
                                  ...opp,
                                  is_live_result: opp.is_live_data !== false,
                                  eligibility_verified: Boolean(
                                    opp.eligibility_criteria
                                  ),
                                }}
                              />
                            ))}
                          </div>
                        </div>
                      )}

                    {/* Live job search cards */}
                    {!isUser &&
                      Array.isArray(sd.jobs) &&
                      sd.jobs.length > 0 && (
                        <div className="mt-3">
                          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                            <p className="text-[11px] font-bold uppercase tracking-[0.18em] text-emerald-400">
                              Job Listings ({sd.jobs.length})
                            </p>
                            {sd.jobs_retrieved_at && (
                              <span className="text-[10px] text-slate-500">
                                Retrieved: {formatTime(sd.jobs_retrieved_at)}
                              </span>
                            )}
                          </div>
                          <div className="grid gap-3 sm:grid-cols-2">
                            {sd.jobs.map((job, idx) => (
                              <JobCard
                                key={job.job_id || job.url || idx}
                                job={job}
                                index={idx + 1}
                                retrievedAt={sd.jobs_retrieved_at}
                                onQuickAction={(cmd) => submitPrompt(cmd)}
                              />
                            ))}
                          </div>
                        </div>
                      )}
                  </div>
                </div>
              );
            })
          )}

          {sending && (
            <div className="flex justify-start">
              <div className="flex items-center gap-3 rounded-2xl border border-indigo-500/20 bg-indigo-500/5 px-4 py-3 text-xs text-indigo-200">
                <div className="h-4 w-4 animate-spin rounded-full border-2 border-indigo-400 border-t-transparent" />
                PlacementPilot is analyzing your request and running tools...
              </div>
            </div>
          )}

          {saveToast && (
            <div
              role="status"
              className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs font-medium text-emerald-300"
            >
              ✓ {saveToast}
            </div>
          )}

          {chatError && (
            <div
              role="alert"
              className="rounded-xl border border-red-500/30 bg-red-500/10 p-3.5 text-xs text-red-300"
            >
              {chatError}
            </div>
          )}

          <div ref={messagesEndRef} />
        </div>

        {/* Contextual Follow-up Chips */}
        {hasRecentJobs && !sending && (
          <div className="flex flex-wrap gap-2 border-t border-slate-800/70 bg-[#0c1424] px-5 py-2.5">
            <span className="self-center text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              Follow up:
            </span>
            {FOLLOWUP_PROMPTS.map((chip) => (
              <button
                key={chip}
                type="button"
                onClick={() => submitPrompt(chip)}
                className="rounded-full border border-slate-700 bg-[#101a2d] px-3 py-1 text-[11px] text-slate-300 transition hover:border-indigo-400 hover:text-white"
              >
                {chip}
              </button>
            ))}
          </div>
        )}

        {/* Chat Input Composer */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            submitPrompt();
          }}
          className="border-t border-slate-800 p-4"
        >
          <div className="flex items-end gap-3">
            <textarea
              rows={2}
              aria-label="Message PlacementPilot AI Assistant"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={sending}
              placeholder="Ask about SDE internships, company openings, eligibility, or your applications... (Enter to send, Shift+Enter for new line)"
              className="flex-1 resize-none rounded-xl border border-slate-700 bg-[#0a1221] px-4 py-3 text-sm text-white outline-none transition placeholder:text-slate-500 focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/20 disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={sending || !input.trim()}
              className="rounded-xl bg-indigo-500 px-5 py-3 text-sm font-bold text-white shadow-lg shadow-indigo-500/20 transition hover:bg-indigo-400 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {sending ? "Sending..." : "Send →"}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
