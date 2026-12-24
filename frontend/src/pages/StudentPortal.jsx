import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Bell,
  BookOpen,
  Bot,
  Briefcase,
  CalendarClock,
  CheckCircle2,
  ClipboardList,
  FileText,
  LayoutDashboard,
  LogOut,
  Menu,
  Moon,
  Plus,
  RefreshCw,
  Settings,
  ShieldCheck,
  Sparkles,
  Sun,
  Terminal,
  Trash2,
  User,
  X,
} from "lucide-react";
import BrandLogo from "../components/BrandLogo.jsx";
import {
  appendApplicationEvent,
  changePassword,
  createActionTask,
  createOrUpdateApplication,
  deactivateAccount,
  deleteActionTask,
  fetchActionTasks,
  fetchAnnouncements,
  fetchApplicationsWithTimeline,
  fetchHealth,
  fetchStudentDashboard,
  fetchStudentProfile,
  fetchUnifiedOpportunities,
  isAbortError,
  updateActionTask,
  updateStudentProfile,
} from "../services/agentApi.js";

const ChatWorkspace = lazy(() => import("../components/ChatWorkspace.jsx"));
const NoticeIntelligenceHub = lazy(() =>
  import("../components/NoticeIntelligenceHub.jsx")
);
const OpportunitiesHub = lazy(() => import("../components/OpportunitiesHub.jsx"));
const HomePage = lazy(() => import("./HomePage.jsx"));

function SectionLoader({ label = "Loading section..." }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex items-center justify-center gap-3 rounded-2xl border border-slate-800 bg-[#0b1222] py-16 text-xs text-slate-300"
    >
      <div className="h-4 w-4 animate-spin rounded-full border-2 border-indigo-400 border-t-transparent" />
      <span>{label}</span>
    </div>
  );
}

const STUDENT_NAV = [
  { id: "dashboard", path: "/student/dashboard", label: "Overview", icon: LayoutDashboard },
  { id: "opportunities", path: "/student/opportunities", label: "Opportunities", icon: Briefcase },
  { id: "applications", path: "/student/applications", label: "My Applications", icon: ClipboardList },
  { id: "documents", path: "/student/documents", label: "Resume & Documents", icon: FileText },
  { id: "interviews", path: "/student/interviews", label: "Interview Tracker", icon: CalendarClock },
  { id: "preparation", path: "/student/preparation", label: "Placement Preparation", icon: BookOpen },
  { id: "assistant", path: "/student/assistant", label: "AI Placement Assistant", icon: Bot },
  { id: "notifications", path: "/student/notifications", label: "Notifications", icon: Bell },
  { id: "profile", path: "/student/profile", label: "My Profile", icon: User },
  { id: "settings", path: "/student/settings", label: "Settings", icon: Settings },
];

const APP_STAGES = [
  "Interested",
  "Saved",
  "Applied",
  "Assessment Scheduled",
  "Assessment Completed",
  "Online Assessment",
  "Shortlisted",
  "Interview Scheduled",
  "Interview Completed",
  "Interview",
  "Offered",
  "Accepted",
  "Rejected",
  "Withdrawn",
];

const INTERVIEW_STAGES = new Set([
  "Assessment Scheduled",
  "Assessment Completed",
  "Online Assessment",
  "Shortlisted",
  "Interview Scheduled",
  "Interview Completed",
  "Interview",
]);

function resolveStudentSection(pathname) {
  const clean = (pathname || "/student/dashboard").toLowerCase();
  if (clean === "/student/inspector") return "inspector";
  const found = STUDENT_NAV.find((n) => n.path === clean);
  return found ? found.id : "dashboard";
}

function SkeletonCards({ count = 4 }) {
  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      {Array.from({ length: count }).map((_, i) => (
        <div
          key={i}
          className="h-28 animate-pulse rounded-2xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900"
        >
          <div className="h-3 w-24 rounded bg-slate-200 dark:bg-slate-800" />
          <div className="mt-4 h-7 w-14 rounded bg-slate-200 dark:bg-slate-800" />
          <div className="mt-3 h-2.5 w-32 rounded bg-slate-100 dark:bg-slate-800/70" />
        </div>
      ))}
    </div>
  );
}

function VerdictBadge({ verdict }) {
  const styles = {
    eligible: "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/30",
    conditionally_eligible: "bg-sky-50 text-sky-700 border-sky-200 dark:bg-sky-500/15 dark:text-sky-300 dark:border-sky-500/30",
    needs_clarification: "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-500/15 dark:text-amber-200 dark:border-amber-500/30",
    not_eligible: "bg-red-50 text-red-700 border-red-200 dark:bg-red-500/15 dark:text-red-300 dark:border-red-500/30",
    unknown: "bg-slate-100 text-slate-700 border-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
  };
  return (
    <span
      className={`inline-flex rounded-full border px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wide ${
        styles[verdict] || styles.unknown
      }`}
    >
      {String(verdict || "unknown").replace(/_/g, " ")}
    </span>
  );
}

export default function StudentPortal({
  authIdentity,
  pathname,
  onNavigate,
  onLogout,
  isDark,
  onToggleTheme,
}) {
  const section = resolveStudentSection(pathname);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [healthOnline, setHealthOnline] = useState(true);
  const [toast, setToast] = useState(null);

  // Overview data
  const [dashData, setDashData] = useState(null);
  const [unifiedPreview, setUnifiedPreview] = useState(null);
  const [dashLoading, setDashLoading] = useState(true);
  const [dashError, setDashError] = useState("");

  // Applications & Interview Tracker data
  const [apps, setApps] = useState([]);
  const [appsLoading, setAppsLoading] = useState(false);
  const [appsError, setAppsError] = useState("");
  const [appStageFilter, setAppStageFilter] = useState("");
  const [newApp, setNewApp] = useState({ company: "", role: "", status: "Applied", deadline: "", notes: "" });
  const [creatingApp, setCreatingApp] = useState(false);
  const [updatingAppId, setUpdatingAppId] = useState(null);
  const [roundForm, setRoundForm] = useState({ appId: null, status: "Interview Scheduled", round_name: "", round_date: "", notes: "" });
  const [savingRound, setSavingRound] = useState(false);

  // Preparation Tasks data
  const [tasks, setTasks] = useState([]);
  const [tasksLoading, setTasksLoading] = useState(false);
  const [tasksError, setTasksError] = useState("");
  const [newTask, setNewTask] = useState({ company_name: "", title: "", due_date: "", priority: "medium" });
  const [creatingTask, setCreatingTask] = useState(false);
  const [busyTaskId, setBusyTaskId] = useState(null);

  // Notifications data
  const [announcements, setAnnouncements] = useState([]);
  const [notifLoading, setNotifLoading] = useState(false);
  const [notifError, setNotifError] = useState("");

  // Profile editor data
  const [profileForm, setProfileForm] = useState({
    full_name: authIdentity?.user?.full_name || "",
    student_identifier: "",
    phone_number: "",
    degree: "B.Tech",
    branch: "",
    graduation_year: "2027",
    cgpa: "",
    grading_scale: "10.0",
    active_backlogs: "0",
    historical_backlogs: "",
    class_10_percentage: "",
    class_12_percentage: "",
    education_gap_years: "",
  });
  const [profileLoading, setProfileLoading] = useState(false);
  const [profileLoadError, setProfileLoadError] = useState("");
  const [profileSaving, setProfileSaving] = useState(false);

  // Settings security forms
  const [curPass, setCurPass] = useState("");
  const [newPass, setNewPass] = useState("");
  const [passwordSaving, setPasswordSaving] = useState(false);
  const [deactPass, setDeactPass] = useState("");
  const [deactivating, setDeactivating] = useState(false);
  const [showDeactConfirm, setShowDeactConfirm] = useState(false);

  const overviewAbortRef = useRef(null);
  const appsAbortRef = useRef(null);
  const tasksAbortRef = useRef(null);
  const notifAbortRef = useRef(null);
  const profileAbortRef = useRef(null);

  const showToast = useCallback((message, type = "success") => {
    setToast({ message, type });
  }, []);

  useEffect(() => {
    if (!toast) return undefined;
    const t = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(t);
  }, [toast]);

  // Close mobile sidebar with Escape key
  useEffect(() => {
    if (!sidebarOpen) return undefined;
    const onKeyDown = (e) => {
      if (e.key === "Escape") setSidebarOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [sidebarOpen]);

  // Backend health check
  useEffect(() => {
    const controller = new AbortController();
    fetchHealth({ signal: controller.signal })
      .then(() => {
        if (!controller.signal.aborted) setHealthOnline(true);
      })
      .catch((err) => {
        if (!isAbortError(err)) setHealthOnline(false);
      });
    return () => controller.abort();
  }, []);

  useEffect(
    () => () => {
      overviewAbortRef.current?.abort();
      appsAbortRef.current?.abort();
      tasksAbortRef.current?.abort();
      notifAbortRef.current?.abort();
      profileAbortRef.current?.abort();
    },
    []
  );

  const loadOverview = useCallback(async () => {
    overviewAbortRef.current?.abort();
    const controller = new AbortController();
    overviewAbortRef.current = controller;
    setDashLoading(true);
    setDashError("");
    try {
      const [dRes, uRes] = await Promise.all([
        fetchStudentDashboard({ signal: controller.signal }),
        fetchUnifiedOpportunities(
          { feed: "for_you", page: 1, page_size: 6 },
          { signal: controller.signal }
        ).catch((err) => (isAbortError(err) ? Promise.reject(err) : null)),
      ]);
      if (overviewAbortRef.current !== controller) return;
      setDashData(dRes);
      setUnifiedPreview(uRes);
    } catch (err) {
      if (isAbortError(err) || overviewAbortRef.current !== controller) return;
      setDashError(err.message || "Could not load student overview.");
    } finally {
      if (overviewAbortRef.current === controller) {
        setDashLoading(false);
      }
    }
  }, []);

  const loadApplications = useCallback(async () => {
    appsAbortRef.current?.abort();
    const controller = new AbortController();
    appsAbortRef.current = controller;
    setAppsLoading(true);
    setAppsError("");
    try {
      const res = await fetchApplicationsWithTimeline({}, { signal: controller.signal });
      if (appsAbortRef.current !== controller) return;
      setApps(res.items || []);
    } catch (err) {
      if (isAbortError(err) || appsAbortRef.current !== controller) return;
      setAppsError(err.message || "Could not load applications.");
    } finally {
      if (appsAbortRef.current === controller) {
        setAppsLoading(false);
      }
    }
  }, []);

  const loadTasks = useCallback(async () => {
    tasksAbortRef.current?.abort();
    const controller = new AbortController();
    tasksAbortRef.current = controller;
    setTasksLoading(true);
    setTasksError("");
    try {
      const res = await fetchActionTasks({}, { signal: controller.signal });
      if (tasksAbortRef.current !== controller) return;
      setTasks(res.items || []);
    } catch (err) {
      if (isAbortError(err) || tasksAbortRef.current !== controller) return;
      setTasksError(err.message || "Could not load preparation tasks.");
    } finally {
      if (tasksAbortRef.current === controller) {
        setTasksLoading(false);
      }
    }
  }, []);

  const loadNotifications = useCallback(async () => {
    notifAbortRef.current?.abort();
    const controller = new AbortController();
    notifAbortRef.current = controller;
    setNotifLoading(true);
    setNotifError("");
    try {
      const annRes = await fetchAnnouncements({ signal: controller.signal });
      if (notifAbortRef.current !== controller) return;
      setAnnouncements(annRes.items || []);
    } catch (err) {
      if (isAbortError(err) || notifAbortRef.current !== controller) return;
      setNotifError(err.message || "Could not load campus announcements.");
    } finally {
      if (notifAbortRef.current === controller) {
        setNotifLoading(false);
      }
    }
  }, []);

  const loadProfile = useCallback(async () => {
    profileAbortRef.current?.abort();
    const controller = new AbortController();
    profileAbortRef.current = controller;
    setProfileLoading(true);
    setProfileLoadError("");
    try {
      const p = await fetchStudentProfile({ signal: controller.signal });
      if (profileAbortRef.current !== controller) return;
      if (p) {
        setProfileForm({
          full_name: p.full_name || authIdentity?.user?.full_name || "",
          student_identifier: p.student_identifier || "",
          phone_number: p.phone_number || "",
          degree: p.degree || "B.Tech",
          branch: p.branch || "",
          graduation_year: String(p.graduation_year || "2027"),
          cgpa: String(p.cgpa ?? ""),
          grading_scale: p.grading_scale || "10.0",
          active_backlogs: String(p.active_backlogs ?? "0"),
          historical_backlogs: p.historical_backlogs != null ? String(p.historical_backlogs) : "",
          class_10_percentage: p.class_10_percentage != null ? String(p.class_10_percentage) : "",
          class_12_percentage: p.class_12_percentage != null ? String(p.class_12_percentage) : "",
          education_gap_years: p.education_gap_years != null ? String(p.education_gap_years) : "",
        });
      }
    } catch (err) {
      if (isAbortError(err) || profileAbortRef.current !== controller) return;
      setProfileLoadError(err.message || "Could not load your saved academic profile.");
    } finally {
      if (profileAbortRef.current === controller) {
        setProfileLoading(false);
      }
    }
  }, [authIdentity]);

  useEffect(() => {
    if (section === "dashboard") loadOverview();
    if (section === "applications" || section === "interviews") loadApplications();
    if (section === "preparation") loadTasks();
    if (section === "notifications") loadNotifications();
    if (section === "profile") loadProfile();
  }, [section, loadOverview, loadApplications, loadTasks, loadNotifications, loadProfile]);

  const interviewApps = useMemo(
    () => apps.filter((a) => INTERVIEW_STAGES.has(a.status)),
    [apps]
  );

  const filteredApps = useMemo(
    () => (appStageFilter ? apps.filter((a) => a.status === appStageFilter) : apps),
    [apps, appStageFilter]
  );

  async function handleCreateApplication(e) {
    e.preventDefault();
    if (creatingApp) return;
    setCreatingApp(true);
    try {
      await createOrUpdateApplication({
        company: newApp.company.trim(),
        role: newApp.role.trim(),
        status: newApp.status,
        deadline: newApp.deadline.trim() || undefined,
        notes: newApp.notes.trim() || undefined,
      });
      setNewApp({ company: "", role: "", status: "Applied", deadline: "", notes: "" });
      showToast("Application tracked successfully.");
      await loadApplications();
    } catch (err) {
      showToast(err.message || "Failed to track application.", "error");
    } finally {
      setCreatingApp(false);
    }
  }

  async function handleUpdateAppStage(appId, nextStatus) {
    if (updatingAppId === appId) return;
    setUpdatingAppId(appId);
    try {
      await appendApplicationEvent(appId, { status: nextStatus });
      showToast(`Application updated to ${nextStatus}.`);
      await loadApplications();
    } catch (err) {
      showToast(err.message || "Could not update stage.", "error");
    } finally {
      setUpdatingAppId(null);
    }
  }

  async function handleAddInterviewRound(e) {
    e.preventDefault();
    if (!roundForm.appId || savingRound) return;
    setSavingRound(true);
    try {
      await appendApplicationEvent(roundForm.appId, {
        status: roundForm.status,
        round_name: roundForm.round_name.trim() || undefined,
        round_date: roundForm.round_date.trim() || undefined,
        notes: roundForm.notes.trim() || undefined,
      });
      setRoundForm({ appId: null, status: "Interview Scheduled", round_name: "", round_date: "", notes: "" });
      showToast("Interview / assessment update logged.");
      await loadApplications();
    } catch (err) {
      showToast(err.message || "Could not log interview update.", "error");
    } finally {
      setSavingRound(false);
    }
  }

  async function handleCreateTask(e) {
    e.preventDefault();
    if (creatingTask) return;
    setCreatingTask(true);
    try {
      await createActionTask({
        company_name: newTask.company_name.trim() || "General Prep",
        title: newTask.title.trim(),
        due_date: newTask.due_date || undefined,
        priority: newTask.priority,
      });
      setNewTask({ company_name: "", title: "", due_date: "", priority: "medium" });
      showToast("Preparation task added.");
      await loadTasks();
    } catch (err) {
      showToast(err.message || "Could not create task.", "error");
    } finally {
      setCreatingTask(false);
    }
  }

  async function handleToggleTask(task) {
    if (busyTaskId === task.task_id) return;
    const nextStatus = task.status === "Completed" ? "Pending" : "Completed";
    setBusyTaskId(task.task_id);
    try {
      await updateActionTask(task.task_id, { status: nextStatus });
      await loadTasks();
    } catch (err) {
      showToast(err.message || "Could not update task.", "error");
    } finally {
      setBusyTaskId(null);
    }
  }

  async function handleDeleteTask(taskId) {
    if (busyTaskId === taskId) return;
    setBusyTaskId(taskId);
    try {
      await deleteActionTask(taskId);
      showToast("Task removed.");
      await loadTasks();
    } catch (err) {
      showToast(err.message || "Could not delete task.", "error");
    } finally {
      setBusyTaskId(null);
    }
  }

  async function handleSaveProfile(e) {
    e.preventDefault();
    if (profileSaving) return;
    setProfileSaving(true);
    try {
      await updateStudentProfile({
        full_name: profileForm.full_name.trim(),
        student_identifier: profileForm.student_identifier.trim() || null,
        phone_number: profileForm.phone_number.trim() || null,
        degree: profileForm.degree.trim(),
        branch: profileForm.branch.trim(),
        graduation_year: Number(profileForm.graduation_year),
        cgpa: Number(profileForm.cgpa),
        grading_scale: profileForm.grading_scale || "10.0",
        active_backlogs: Number(profileForm.active_backlogs || 0),
        historical_backlogs:
          profileForm.historical_backlogs !== "" ? Number(profileForm.historical_backlogs) : null,
        class_10_percentage:
          profileForm.class_10_percentage !== "" ? Number(profileForm.class_10_percentage) : null,
        class_12_percentage:
          profileForm.class_12_percentage !== "" ? Number(profileForm.class_12_percentage) : null,
        education_gap_years:
          profileForm.education_gap_years !== "" ? Number(profileForm.education_gap_years) : null,
      });
      showToast("Academic profile saved and opportunity eligibility recalculated.");
    } catch (err) {
      showToast(err.message || "Could not save profile.", "error");
    } finally {
      setProfileSaving(false);
    }
  }

  async function handleChangePassword(e) {
    e.preventDefault();
    if (passwordSaving) return;
    if (newPass.length < 8) {
      showToast("New password must be at least 8 characters long.", "error");
      return;
    }
    setPasswordSaving(true);
    try {
      await changePassword({ current_password: curPass, new_password: newPass });
      setCurPass("");
      setNewPass("");
      showToast("Password updated securely.");
    } catch (err) {
      showToast(err.message || "Password update failed.", "error");
    } finally {
      setPasswordSaving(false);
    }
  }

  async function handleDeactivate(e) {
    e.preventDefault();
    if (deactivating) return;
    setDeactivating(true);
    try {
      await deactivateAccount(deactPass);
      onLogout();
    } catch (err) {
      showToast(err.message || "Account deactivation failed.", "error");
    } finally {
      setDeactivating(false);
    }
  }

  const activeNavMeta =
    STUDENT_NAV.find((n) => n.id === section) || {
      label: section === "inspector" ? "Agent Run Inspector" : "Student Dashboard",
    };

  const navClick = (path) => {
    setSidebarOpen(false);
    onNavigate(path);
  };

  return (
    <div className="flex min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      {/* Mobile sidebar backdrop */}
      {sidebarOpen && (
        <div
          className="fixed inset-0 z-40 bg-slate-900/50 backdrop-blur-xs lg:hidden"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      {/* Left Student Sidebar */}
      <aside
        aria-label="Student navigation sidebar"
        className={`fixed inset-y-0 left-0 z-50 flex w-64 flex-col border-r border-slate-200 bg-white transition-transform duration-200 dark:border-slate-800 dark:bg-slate-900 lg:static lg:translate-x-0 ${
          sidebarOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-4 py-4 dark:border-slate-800">
          <BrandLogo
            size="sm"
            subtitle={authIdentity?.institution?.institution_code || "Student Portal"}
            onClick={() => navClick("/student/dashboard")}
          />
          <button
            type="button"
            onClick={() => setSidebarOpen(false)}
            aria-label="Close sidebar"
            className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 lg:hidden dark:hover:bg-slate-800"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <nav className="flex-1 space-y-1 overflow-y-auto px-3 py-4">
          {STUDENT_NAV.map((item) => {
            const Icon = item.icon;
            const active = section === item.id;
            return (
              <button
                key={item.id}
                type="button"
                aria-current={active ? "page" : undefined}
                onClick={() => navClick(item.path)}
                className={`flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-xs font-semibold transition ${
                  active
                    ? "bg-indigo-50 text-indigo-700 shadow-2xs dark:bg-indigo-500/15 dark:text-indigo-300"
                    : "text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800/70 dark:hover:text-white"
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span className="truncate">{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="border-t border-slate-200 p-3 dark:border-slate-800">
          <div className="rounded-xl bg-slate-50 px-3 py-2.5 dark:bg-slate-800/60">
            <p className="truncate text-xs font-bold text-slate-900 dark:text-white">
              {authIdentity?.user?.full_name}
            </p>
            <p className="truncate text-[11px] text-slate-500 dark:text-slate-400">
              {authIdentity?.institution?.institution_name}
            </p>
          </div>
          <button
            type="button"
            onClick={onLogout}
            className="mt-2 flex w-full items-center justify-center gap-2 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs font-bold text-red-700 transition hover:bg-red-100 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300 dark:hover:bg-red-500/20"
          >
            <LogOut className="h-3.5 w-3.5" />
            Sign Out
          </button>
        </div>
      </aside>

      {/* Main Content Shell */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top Header */}
        <header className="sticky top-0 z-30 flex items-center justify-between gap-3 border-b border-slate-200 bg-white/90 px-4 py-3 backdrop-blur-md sm:px-6 dark:border-slate-800 dark:bg-slate-900/90">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => setSidebarOpen(true)}
              aria-label="Open menu"
              aria-expanded={sidebarOpen}
              className="rounded-xl border border-slate-200 p-2 text-slate-600 hover:bg-slate-100 lg:hidden dark:border-slate-800 dark:text-slate-300"
            >
              <Menu className="h-4 w-4" />
            </button>
            <div>
              <h1 className="text-base font-extrabold text-slate-900 sm:text-lg dark:text-white">
                {activeNavMeta.label}
              </h1>
              <p className="hidden text-[11px] text-slate-500 sm:block dark:text-slate-400">
                Student Workspace · {authIdentity?.institution?.institution_name}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <span
              className={`hidden items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold sm:inline-flex ${
                healthOnline
                  ? "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300"
                  : "border-red-200 bg-red-50 text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  healthOnline ? "bg-emerald-500" : "bg-red-500"
                }`}
              />
              {healthOnline ? "Connected" : "Offline"}
            </span>
            <button
              type="button"
              onClick={() => navClick("/student/notifications")}
              aria-label="Notifications"
              className="rounded-xl border border-slate-200 p-2 text-slate-600 transition hover:bg-slate-100 dark:border-slate-800 dark:text-slate-300 dark:hover:bg-slate-800"
            >
              <Bell className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={onToggleTheme}
              aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
              className="rounded-xl border border-slate-200 p-2 text-slate-600 transition hover:bg-slate-100 dark:border-slate-800 dark:text-slate-300 dark:hover:bg-slate-800"
            >
              {isDark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
          </div>
        </header>

        {/* Toast Notification */}
        {toast && (
          <div className="fixed right-5 bottom-5 z-50 max-w-sm">
            <div
              role={toast.type === "error" ? "alert" : "status"}
              aria-live="polite"
              className={`flex items-center gap-2.5 rounded-xl border px-4 py-3 text-xs font-semibold shadow-lg ${
                toast.type === "error"
                  ? "border-red-200 bg-red-50 text-red-800 dark:border-red-500/40 dark:bg-red-950 dark:text-red-200"
                  : "border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-500/40 dark:bg-emerald-950 dark:text-emerald-200"
              }`}
            >
              {toast.type === "error" ? (
                <AlertCircle className="h-4 w-4 shrink-0" />
              ) : (
                <CheckCircle2 className="h-4 w-4 shrink-0" />
              )}
              <span>{toast.message}</span>
            </div>
          </div>
        )}

        {/* Section Content */}
        <main className="mx-auto w-full max-w-7xl flex-1 p-4 sm:p-6 lg:p-8">
          {/* 1. OVERVIEW */}
          {section === "dashboard" && (
            <div className="space-y-6">
              {dashLoading ? (
                <SkeletonCards count={4} />
              ) : dashError ? (
                <div
                  role="alert"
                  className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-red-200 bg-red-50 p-5 text-sm text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                >
                  <span>{dashError}</span>
                  <button
                    type="button"
                    onClick={loadOverview}
                    className="rounded-xl border border-red-300 bg-white px-3.5 py-1.5 text-xs font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                  >
                    Retry
                  </button>
                </div>
              ) : (
                <>
                  {/* Welcome & Profile Bar */}
                  <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                    <div className="flex flex-wrap items-center justify-between gap-4">
                      <div>
                        <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-600 dark:text-indigo-400">
                          {dashData?.student?.institution_name} · {dashData?.student?.institution_code}
                        </p>
                        <h2 className="mt-1 text-2xl font-extrabold text-slate-900 dark:text-white">
                          Welcome back, {dashData?.student?.full_name || authIdentity?.user?.full_name}
                        </h2>
                        <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                          {dashData?.profile
                            ? `${dashData.profile.degree || "Degree"} · ${dashData.profile.branch} · Batch ${dashData.profile.graduation_year || "—"} · CGPA ${dashData.profile.cgpa} · ${dashData.profile.active_backlogs} active backlog(s)`
                            : "Complete your academic profile to unlock automatic eligibility checks."}
                        </p>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <button
                          type="button"
                          onClick={() => navClick("/student/opportunities")}
                          className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white shadow-xs transition hover:bg-indigo-700"
                        >
                          <Briefcase className="h-3.5 w-3.5" />
                          Browse Opportunities
                        </button>
                        <button
                          type="button"
                          onClick={() => navClick("/student/profile")}
                          className="rounded-xl border border-slate-200 bg-white px-4 py-2 text-xs font-bold text-slate-700 transition hover:border-indigo-300 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
                        >
                          Edit Profile
                        </button>
                      </div>
                    </div>

                    <div className="mt-5">
                      <div className="flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
                        <span>Academic Profile Completion</span>
                        <span className="font-bold text-slate-900 dark:text-white">
                          {dashData?.profile_completion_pct ?? 0}%
                        </span>
                      </div>
                      <div className="mt-1.5 h-2 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
                        <div
                          className="h-full rounded-full bg-indigo-600 transition-all"
                          style={{ width: `${dashData?.profile_completion_pct ?? 0}%` }}
                        />
                      </div>
                    </div>
                  </div>

                  {/* Real KPI Cards */}
                  <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                    {[
                      {
                        label: "For You Opportunities",
                        val: unifiedPreview?.counts?.for_you ?? dashData?.eligible_count ?? 0,
                        sub: `${unifiedPreview?.counts?.eligible ?? dashData?.eligible_count ?? 0} confirmed eligible`,
                        onClick: () => navClick("/student/opportunities"),
                      },
                      {
                        label: "Upcoming Deadlines",
                        val: dashData?.upcoming_deadlines?.length ?? 0,
                        sub: "confirmed campus notice dates",
                        onClick: () => navClick("/student/documents"),
                      },
                      {
                        label: "Pending Prep Tasks",
                        val: dashData?.pending_tasks_count ?? 0,
                        sub: "action checklist items",
                        onClick: () => navClick("/student/preparation"),
                      },
                      {
                        label: "My Applications",
                        val: dashData?.total_applications ?? 0,
                        sub: "tracked across 10 stages",
                        onClick: () => navClick("/student/applications"),
                      },
                    ].map((kpi) => (
                      <button
                        key={kpi.label}
                        type="button"
                        onClick={kpi.onClick}
                        className="rounded-2xl border border-slate-200 bg-white p-5 text-left shadow-xs transition hover:border-indigo-300 hover:shadow-md dark:border-slate-800 dark:bg-slate-900 dark:hover:border-indigo-500/50"
                      >
                        <p className="text-xs font-semibold text-slate-500 dark:text-slate-400">
                          {kpi.label}
                        </p>
                        <p className="mt-2 text-3xl font-extrabold text-slate-900 dark:text-white">
                          {kpi.val}
                        </p>
                        <p className="mt-1 text-[11px] text-slate-500">{kpi.sub}</p>
                      </button>
                    ))}
                  </div>

                  {/* Personalized Opportunities & Campus Updates Grid */}
                  <div className="grid gap-6 lg:grid-cols-12">
                    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs lg:col-span-7 dark:border-slate-800 dark:bg-slate-900">
                      <div className="flex items-center justify-between">
                        <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                          Recommended For You
                        </h3>
                        <button
                          type="button"
                          onClick={() => navClick("/student/opportunities")}
                          className="text-xs font-bold text-indigo-600 hover:text-indigo-700 dark:text-indigo-400"
                        >
                          Open Full Hub →
                        </button>
                      </div>
                      <div className="mt-4 space-y-2.5">
                        {(unifiedPreview?.items || []).length === 0 ? (
                          <div className="rounded-xl border border-dashed border-slate-200 p-6 text-center text-xs text-slate-500 dark:border-slate-800">
                            No published campus notices or discovered off-campus jobs yet. Run a search in AI Placement Assistant or check back when your Placement Officer publishes drives.
                          </div>
                        ) : (
                          unifiedPreview.items.slice(0, 5).map((item) => (
                            <div
                              key={item.id}
                              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200/80 bg-slate-50/70 px-3.5 py-3 dark:border-slate-800 dark:bg-slate-800/40"
                            >
                              <div className="min-w-0">
                                <p className="truncate text-xs font-bold text-slate-900 dark:text-white">
                                  {item.title} ·{" "}
                                  <span className="text-indigo-600 dark:text-indigo-400">
                                    {item.company}
                                  </span>
                                </p>
                                <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
                                  {item.opportunity_type_label} · {item.compensation_display}
                                  {item.deadline ? ` · Due ${item.deadline}` : ""}
                                </p>
                              </div>
                              <VerdictBadge verdict={item.eligibility?.verdict} />
                            </div>
                          ))
                        )}
                      </div>
                    </div>

                    <div className="space-y-6 lg:col-span-5">
                      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                        <div className="flex items-center justify-between">
                          <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                            Upcoming Deadlines
                          </h3>
                          <button
                            type="button"
                            onClick={() => navClick("/student/preparation")}
                            className="text-xs font-bold text-indigo-600 dark:text-indigo-400"
                          >
                            Tasks →
                          </button>
                        </div>
                        <div className="mt-3 space-y-2">
                          {(dashData?.upcoming_deadlines || []).length === 0 ? (
                            <p className="text-xs text-slate-500">No upcoming deadlines recorded.</p>
                          ) : (
                            dashData.upcoming_deadlines.slice(0, 4).map((d) => (
                              <div
                                key={d.notice_id}
                                className="flex items-center justify-between rounded-xl border border-slate-200/80 bg-slate-50 px-3 py-2 text-xs dark:border-slate-800 dark:bg-slate-800/40"
                              >
                                <span className="truncate font-semibold text-slate-800 dark:text-slate-200">
                                  {d.company_name}
                                </span>
                                <span className="shrink-0 font-mono text-[11px] font-bold text-indigo-600 dark:text-indigo-400">
                                  {d.deadline_iso}
                                </span>
                              </div>
                            ))
                          )}
                        </div>
                      </div>

                      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                        <div className="flex items-center justify-between">
                          <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                            Campus Announcements
                          </h3>
                          <button
                            type="button"
                            onClick={() => navClick("/student/notifications")}
                            className="text-xs font-bold text-indigo-600 dark:text-indigo-400"
                          >
                            All →
                          </button>
                        </div>
                        <div className="mt-3 space-y-2">
                          {(dashData?.announcements || []).length === 0 ? (
                            <p className="text-xs text-slate-500">
                              No announcements from your Placement Cell yet.
                            </p>
                          ) : (
                            dashData.announcements.slice(0, 3).map((a) => (
                              <div
                                key={a.announcement_id}
                                className="rounded-xl border border-slate-200/80 bg-slate-50 p-3 text-xs dark:border-slate-800 dark:bg-slate-800/40"
                              >
                                <p className="font-bold text-slate-900 dark:text-white">{a.title}</p>
                                <p className="mt-1 line-clamp-2 text-slate-600 dark:text-slate-400">
                                  {a.body}
                                </p>
                              </div>
                            ))
                          )}
                        </div>
                      </div>
                    </div>
                  </div>
                </>
              )}
            </div>
          )}

          {/* 2. OPPORTUNITIES HUB (Reuses Unified OpportunitiesHub.jsx) */}
          {section === "opportunities" && (
            <div className="pp-embedded-surface rounded-2xl border border-slate-200 bg-[#0b1222] p-4 shadow-sm sm:p-6 dark:border-slate-800">
              <Suspense fallback={<SectionLoader label="Loading Opportunities Hub..." />}>
                <OpportunitiesHub />
              </Suspense>
            </div>
          )}

          {/* 3. MY APPLICATIONS */}
          {section === "applications" && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                  Track a New Application
                </h2>
                <form onSubmit={handleCreateApplication} className="mt-3 grid gap-3 sm:grid-cols-5">
                  <input
                    type="text"
                    required
                    aria-label="Company name"
                    value={newApp.company}
                    onChange={(e) => setNewApp({ ...newApp, company: e.target.value })}
                    placeholder="Company name"
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <input
                    type="text"
                    required
                    aria-label="Role or position"
                    value={newApp.role}
                    onChange={(e) => setNewApp({ ...newApp, role: e.target.value })}
                    placeholder="Role / Position"
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <select
                    aria-label="Application stage"
                    value={newApp.status}
                    onChange={(e) => setNewApp({ ...newApp, status: e.target.value })}
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  >
                    {APP_STAGES.map((st) => (
                      <option key={st} value={st}>
                        {st}
                      </option>
                    ))}
                  </select>
                  <input
                    type="date"
                    aria-label="Application deadline"
                    value={newApp.deadline}
                    onChange={(e) => setNewApp({ ...newApp, deadline: e.target.value })}
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <button
                    type="submit"
                    disabled={creatingApp}
                    className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    {creatingApp ? "Adding..." : "Add Application"}
                  </button>
                </form>
              </div>

              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                    My Applications ({filteredApps.length})
                  </h3>
                  <div className="flex items-center gap-2">
                    <select
                      aria-label="Filter applications by stage"
                      value={appStageFilter}
                      onChange={(e) => setAppStageFilter(e.target.value)}
                      className="rounded-xl border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
                    >
                      <option value="">All stages</option>
                      {APP_STAGES.map((st) => (
                        <option key={st} value={st}>
                          {st}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      aria-label="Refresh applications"
                      disabled={appsLoading}
                      onClick={loadApplications}
                      className="rounded-xl border border-slate-200 p-2 text-slate-600 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:text-slate-300"
                    >
                      <RefreshCw className={`h-3.5 w-3.5 ${appsLoading ? "animate-spin" : ""}`} />
                    </button>
                  </div>
                </div>

                {appsError && (
                  <div
                    role="alert"
                    className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                  >
                    <span>{appsError}</span>
                    <button
                      type="button"
                      onClick={loadApplications}
                      className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                    >
                      Retry
                    </button>
                  </div>
                )}

                {appsLoading ? (
                  <p className="py-10 text-center text-xs text-slate-500">Loading applications...</p>
                ) : filteredApps.length === 0 ? (
                  <div className="mt-4 rounded-xl border border-dashed border-slate-200 p-10 text-center text-xs text-slate-500 dark:border-slate-800">
                    No applications tracked yet. Save or track an opportunity from the Opportunities Hub or add one above.
                  </div>
                ) : (
                  <div className="mt-4 overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-200 text-slate-500 dark:border-slate-800">
                        <tr>
                          <th className="py-2 pr-3">Company & Role</th>
                          <th className="py-2 pr-3">Current Stage</th>
                          <th className="py-2 pr-3">Deadline</th>
                          <th className="py-2 pr-3">Events</th>
                          <th className="py-2">Update Stage</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                        {filteredApps.map((a) => (
                          <tr key={a.id}>
                            <td className="py-3 pr-3">
                              <p className="font-bold text-slate-900 dark:text-white">{a.company}</p>
                              <p className="text-[11px] text-slate-500">{a.role}</p>
                            </td>
                            <td className="py-3 pr-3">
                              <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-[11px] font-bold text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300">
                                {a.status}
                              </span>
                            </td>
                            <td className="py-3 pr-3 text-slate-600 dark:text-slate-400">
                              {a.deadline || "—"}
                            </td>
                            <td className="py-3 pr-3 text-slate-600 dark:text-slate-400">
                              {(a.events || []).length} update(s)
                            </td>
                            <td className="py-3">
                              <select
                                aria-label={`Update status for ${a.company}`}
                                disabled={updatingAppId === a.id}
                                value={a.status}
                                onChange={(e) => handleUpdateAppStage(a.id, e.target.value)}
                                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-slate-800 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                              >
                                {APP_STAGES.map((st) => (
                                  <option key={st} value={st}>
                                    {st}
                                  </option>
                                ))}
                              </select>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 4. RESUME & DOCUMENTS (Reuses NoticeIntelligenceHub.jsx) */}
          {section === "documents" && (
            <div className="pp-embedded-surface rounded-2xl border border-slate-200 bg-[#0b1222] p-4 shadow-sm sm:p-6 dark:border-slate-800">
              <Suspense fallback={<SectionLoader label="Loading Notice Intelligence Hub..." />}>
                <NoticeIntelligenceHub />
              </Suspense>
            </div>
          )}

          {/* 5. INTERVIEW TRACKER */}
          {section === "interviews" && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                      Active Assessments & Interviews ({interviewApps.length})
                    </h2>
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                      Applications currently in Online Assessment, Shortlisted, or Interview stages.
                    </p>
                  </div>
                  <button
                    type="button"
                    aria-label="Refresh interview tracker"
                    disabled={appsLoading}
                    onClick={loadApplications}
                    className="rounded-xl border border-slate-200 p-2 text-slate-600 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:text-slate-300"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${appsLoading ? "animate-spin" : ""}`} />
                  </button>
                </div>

                {appsError && (
                  <div
                    role="alert"
                    className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                  >
                    <span>{appsError}</span>
                    <button
                      type="button"
                      onClick={loadApplications}
                      className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                    >
                      Retry
                    </button>
                  </div>
                )}

                {appsLoading ? (
                  <p className="py-10 text-center text-xs text-slate-500">
                    Loading interview rounds...
                  </p>
                ) : interviewApps.length === 0 ? (
                  <div className="mt-4 rounded-xl border border-dashed border-slate-200 p-10 text-center text-xs text-slate-500 dark:border-slate-800">
                    No active assessment or interview rounds yet. Update an application to &ldquo;Assessment Scheduled&rdquo; or &ldquo;Interview Scheduled&rdquo; in My Applications to track rounds here.
                  </div>
                ) : (
                  <div className="mt-4 grid gap-4 md:grid-cols-2">
                    {interviewApps.map((a) => (
                      <div
                        key={a.id}
                        className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-800/40"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                              {a.company} — {a.role}
                            </h3>
                            <p className="mt-0.5 text-[11px] font-semibold text-indigo-600 dark:text-indigo-400">
                              {a.status}
                            </p>
                          </div>
                          <button
                            type="button"
                            onClick={() =>
                              setRoundForm({
                                appId: a.id,
                                status: "Interview Scheduled",
                                round_name: "",
                                round_date: "",
                                notes: "",
                              })
                            }
                            className="rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-[11px] font-bold text-indigo-700 hover:bg-indigo-100 dark:border-indigo-500/30 dark:bg-indigo-500/15 dark:text-indigo-300"
                          >
                            + Log Round
                          </button>
                        </div>
                        <div className="mt-3 space-y-1.5 border-t border-slate-200 pt-2.5 text-[11px] text-slate-600 dark:border-slate-700 dark:text-slate-300">
                          {(a.events || []).slice(0, 4).map((ev) => (
                            <p key={ev.id}>
                              <strong>{ev.status}</strong>
                              {ev.round_name ? ` · ${ev.round_name}` : ""}
                              {ev.round_date ? ` (${ev.round_date})` : ""}
                              {ev.notes ? ` — ${ev.notes}` : ""}
                            </p>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                )}

                {roundForm.appId && (
                  <form
                    onSubmit={handleAddInterviewRound}
                    className="mt-5 grid gap-3 rounded-xl border border-indigo-200 bg-indigo-50/60 p-4 sm:grid-cols-4 dark:border-indigo-500/30 dark:bg-indigo-950/30"
                  >
                    <select
                      aria-label="Interview round stage"
                      value={roundForm.status}
                      onChange={(e) => setRoundForm({ ...roundForm, status: e.target.value })}
                      className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                    >
                      {APP_STAGES.map((st) => (
                        <option key={st} value={st}>
                          {st}
                        </option>
                      ))}
                    </select>
                    <input
                      type="text"
                      aria-label="Round name"
                      placeholder="Round name (e.g. Technical Round 1)"
                      value={roundForm.round_name}
                      onChange={(e) => setRoundForm({ ...roundForm, round_name: e.target.value })}
                      className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                    />
                    <input
                      type="date"
                      aria-label="Round date"
                      value={roundForm.round_date}
                      onChange={(e) => setRoundForm({ ...roundForm, round_date: e.target.value })}
                      className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                    />
                    <div className="flex gap-2">
                      <button
                        type="submit"
                        disabled={savingRound}
                        className="flex-1 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                      >
                        {savingRound ? "Saving..." : "Save"}
                      </button>
                      <button
                        type="button"
                        disabled={savingRound}
                        onClick={() => setRoundForm({ ...roundForm, appId: null })}
                        className="rounded-lg border border-slate-300 px-2.5 py-2 text-xs text-slate-600 disabled:opacity-50 dark:border-slate-700 dark:text-slate-300"
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                )}
              </div>
            </div>
          )}

          {/* 6. PLACEMENT PREPARATION */}
          {section === "preparation" && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                  Add Preparation Task
                </h2>
                <form onSubmit={handleCreateTask} className="mt-3 grid gap-3 sm:grid-cols-5">
                  <input
                    type="text"
                    aria-label="Company or topic"
                    value={newTask.company_name}
                    onChange={(e) => setNewTask({ ...newTask, company_name: e.target.value })}
                    placeholder="Company / Topic"
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <input
                    type="text"
                    required
                    aria-label="Preparation task title"
                    value={newTask.title}
                    onChange={(e) => setNewTask({ ...newTask, title: e.target.value })}
                    placeholder="Task (e.g. Practice DSA graphs)"
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs sm:col-span-2 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <input
                    type="date"
                    aria-label="Task due date"
                    value={newTask.due_date}
                    onChange={(e) => setNewTask({ ...newTask, due_date: e.target.value })}
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <button
                    type="submit"
                    disabled={creatingTask}
                    className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    {creatingTask ? "Adding..." : "Add Task"}
                  </button>
                </form>
              </div>

              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                    Action Checklist ({tasks.length})
                  </h3>
                  <button
                    type="button"
                    aria-label="Refresh preparation tasks"
                    disabled={tasksLoading}
                    onClick={loadTasks}
                    className="rounded-xl border border-slate-200 p-2 text-slate-600 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:text-slate-300"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${tasksLoading ? "animate-spin" : ""}`} />
                  </button>
                </div>
                {tasksError && (
                  <div
                    role="alert"
                    className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                  >
                    <span>{tasksError}</span>
                    <button
                      type="button"
                      onClick={loadTasks}
                      className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                    >
                      Retry
                    </button>
                  </div>
                )}
                {tasksLoading ? (
                  <p className="py-8 text-center text-xs text-slate-500">Loading tasks...</p>
                ) : tasks.length === 0 ? (
                  <div className="mt-4 rounded-xl border border-dashed border-slate-200 p-10 text-center text-xs text-slate-500 dark:border-slate-800">
                    No preparation tasks yet. Add one above or generate an action plan from an approved placement notice.
                  </div>
                ) : (
                  <div className="mt-4 space-y-2.5">
                    {tasks.map((t) => (
                      <div
                        key={t.task_id}
                        className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 dark:border-slate-800 dark:bg-slate-800/40"
                      >
                        <label className="flex cursor-pointer items-start gap-3">
                          <input
                            type="checkbox"
                            disabled={busyTaskId === t.task_id}
                            checked={t.status === "Completed"}
                            onChange={() => handleToggleTask(t)}
                            className="mt-0.5 h-4 w-4 rounded accent-indigo-600 disabled:opacity-50"
                          />
                          <div>
                            <p
                              className={`text-xs font-bold ${
                                t.status === "Completed"
                                  ? "text-slate-400 line-through"
                                  : "text-slate-900 dark:text-white"
                              }`}
                            >
                              {t.title}
                            </p>
                            <p className="text-[11px] text-slate-500">
                              {t.company_name} · Priority: {t.priority}
                              {t.due_date ? ` · Due ${t.due_date}` : ""}
                              {t.is_overdue ? " · OVERDUE" : ""}
                            </p>
                          </div>
                        </label>
                        <button
                          type="button"
                          disabled={busyTaskId === t.task_id}
                          aria-label={`Delete task ${t.title}`}
                          onClick={() => handleDeleteTask(t.task_id)}
                          className="rounded-lg p-1.5 text-slate-400 hover:bg-red-50 hover:text-red-600 disabled:opacity-40 dark:hover:bg-red-500/15"
                        >
                          <Trash2 className="h-4 w-4" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 7. AI PLACEMENT ASSISTANT (Reuses ChatWorkspace.jsx + Run Inspector shortcut) */}
          {section === "assistant" && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-200 bg-white px-5 py-3.5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
                  <Sparkles className="h-4 w-4 text-indigo-600 dark:text-indigo-400" />
                  <span>
                    Ask natural-language placement, eligibility, or live off-campus search questions.
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => navClick("/student/inspector")}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 px-3 py-1.5 text-xs font-bold text-slate-700 hover:border-indigo-300 dark:border-slate-700 dark:text-slate-200"
                >
                  <Terminal className="h-3.5 w-3.5" />
                  Open Agent Run Inspector
                </button>
              </div>
              <div className="pp-embedded-surface rounded-2xl border border-slate-200 bg-[#0b1222] p-3 shadow-sm sm:p-4 dark:border-slate-800">
                <Suspense fallback={<SectionLoader label="Loading AI Placement Assistant..." />}>
                  <ChatWorkspace />
                </Suspense>
              </div>
            </div>
          )}

          {/* Preserved Legacy Agent Run Inspector */}
          {section === "inspector" && (
            <div className="space-y-4">
              <button
                type="button"
                onClick={() => navClick("/student/assistant")}
                className="rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-bold text-slate-700 hover:border-indigo-300 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
              >
                ← Back to AI Placement Assistant
              </button>
              <div className="pp-embedded-surface rounded-2xl border border-slate-200 shadow-sm dark:border-slate-800">
                <Suspense fallback={<SectionLoader label="Loading Agent Run Inspector..." />}>
                  <HomePage authIdentity={authIdentity} onLogout={onLogout} />
                </Suspense>
              </div>
            </div>
          )}

          {/* 8. NOTIFICATIONS */}
          {section === "notifications" && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex items-center justify-between gap-2">
                  <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                    Campus Placement Announcements ({announcements.length})
                  </h2>
                  <button
                    type="button"
                    aria-label="Refresh notifications"
                    disabled={notifLoading}
                    onClick={loadNotifications}
                    className="rounded-xl border border-slate-200 p-2 text-slate-600 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:text-slate-300"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${notifLoading ? "animate-spin" : ""}`} />
                  </button>
                </div>
                {notifError && (
                  <div
                    role="alert"
                    className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                  >
                    <span>{notifError}</span>
                    <button
                      type="button"
                      onClick={loadNotifications}
                      className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                    >
                      Retry
                    </button>
                  </div>
                )}
                {notifLoading ? (
                  <p className="py-8 text-center text-xs text-slate-500">Loading notifications...</p>
                ) : announcements.length === 0 ? (
                  <p className="mt-3 text-xs text-slate-500">
                    No campus announcements published yet.
                  </p>
                ) : (
                  <div className="mt-4 space-y-3">
                    {announcements.map((a) => (
                      <div
                        key={a.announcement_id}
                        className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-800/40"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <h3 className="text-xs font-bold text-slate-900 dark:text-white">
                            {a.title}
                          </h3>
                          <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-bold uppercase text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300">
                            {a.priority}
                          </span>
                        </div>
                        <p className="mt-1.5 text-xs text-slate-600 dark:text-slate-300">{a.body}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 9. MY PROFILE */}
          {section === "profile" && (
            <div className="mx-auto max-w-3xl rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 className="text-base font-extrabold text-slate-900 dark:text-white">
                    Academic & Eligibility Profile
                  </h2>
                  <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                    Every save automatically recalculates your deterministic eligibility across all visible campus notices and opportunities.
                  </p>
                </div>
                {profileLoading && (
                  <span className="text-[11px] font-medium text-indigo-600 dark:text-indigo-400">
                    Loading profile...
                  </span>
                )}
              </div>

              {profileLoadError && (
                <div
                  role="alert"
                  className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                >
                  <span>{profileLoadError}</span>
                  <button
                    type="button"
                    onClick={loadProfile}
                    className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                  >
                    Retry
                  </button>
                </div>
              )}

              <form onSubmit={handleSaveProfile} className="mt-5 grid gap-4 sm:grid-cols-2">
                <div>
                  <label htmlFor="sp-full-name" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Full Name
                  </label>
                  <input
                    id="sp-full-name"
                    type="text"
                    required
                    value={profileForm.full_name}
                    onChange={(e) => setProfileForm({ ...profileForm, full_name: e.target.value })}
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-student-id" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Enrollment / Roll ID
                  </label>
                  <input
                    id="sp-student-id"
                    type="text"
                    value={profileForm.student_identifier}
                    onChange={(e) =>
                      setProfileForm({ ...profileForm, student_identifier: e.target.value })
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-degree" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Degree
                  </label>
                  <input
                    id="sp-degree"
                    type="text"
                    required
                    value={profileForm.degree}
                    onChange={(e) => setProfileForm({ ...profileForm, degree: e.target.value })}
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-branch" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Branch / Department
                  </label>
                  <input
                    id="sp-branch"
                    type="text"
                    required
                    value={profileForm.branch}
                    onChange={(e) => setProfileForm({ ...profileForm, branch: e.target.value })}
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-grad-year" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Graduation Year
                  </label>
                  <input
                    id="sp-grad-year"
                    type="number"
                    required
                    value={profileForm.graduation_year}
                    onChange={(e) =>
                      setProfileForm({ ...profileForm, graduation_year: e.target.value })
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label htmlFor="sp-cgpa" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                      CGPA / CPI
                    </label>
                    <input
                      id="sp-cgpa"
                      type="number"
                      step="0.01"
                      required
                      value={profileForm.cgpa}
                      onChange={(e) => setProfileForm({ ...profileForm, cgpa: e.target.value })}
                      className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                    />
                  </div>
                  <div>
                    <label htmlFor="sp-scale" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                      Scale
                    </label>
                    <select
                      id="sp-scale"
                      value={profileForm.grading_scale}
                      onChange={(e) =>
                        setProfileForm({ ...profileForm, grading_scale: e.target.value })
                      }
                      className="w-full rounded-xl border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                    >
                      <option value="10.0">10.0</option>
                      <option value="4.0">4.0</option>
                    </select>
                  </div>
                </div>
                <div>
                  <label htmlFor="sp-active-backlogs" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Active Backlogs
                  </label>
                  <input
                    id="sp-active-backlogs"
                    type="number"
                    min="0"
                    value={profileForm.active_backlogs}
                    onChange={(e) =>
                      setProfileForm({ ...profileForm, active_backlogs: e.target.value })
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-hist-backlogs" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Historical Backlogs (optional)
                  </label>
                  <input
                    id="sp-hist-backlogs"
                    type="number"
                    min="0"
                    value={profileForm.historical_backlogs}
                    onChange={(e) =>
                      setProfileForm({ ...profileForm, historical_backlogs: e.target.value })
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-class10" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Class 10 Percentage (optional)
                  </label>
                  <input
                    id="sp-class10"
                    type="number"
                    step="0.1"
                    min="0"
                    max="100"
                    value={profileForm.class_10_percentage}
                    onChange={(e) =>
                      setProfileForm({ ...profileForm, class_10_percentage: e.target.value })
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-class12" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Class 12 Percentage (optional)
                  </label>
                  <input
                    id="sp-class12"
                    type="number"
                    step="0.1"
                    min="0"
                    max="100"
                    value={profileForm.class_12_percentage}
                    onChange={(e) =>
                      setProfileForm({ ...profileForm, class_12_percentage: e.target.value })
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-gap-years" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Education Gap Years (optional)
                  </label>
                  <input
                    id="sp-gap-years"
                    type="number"
                    min="0"
                    max="20"
                    value={profileForm.education_gap_years}
                    onChange={(e) =>
                      setProfileForm({ ...profileForm, education_gap_years: e.target.value })
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="sp-phone" className="mb-1 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Phone Number (optional)
                  </label>
                  <input
                    id="sp-phone"
                    type="tel"
                    value={profileForm.phone_number}
                    onChange={(e) =>
                      setProfileForm({ ...profileForm, phone_number: e.target.value })
                    }
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                </div>

                <div className="sm:col-span-2">
                  <button
                    type="submit"
                    disabled={profileSaving}
                    className="rounded-xl bg-indigo-600 px-5 py-2.5 text-xs font-bold text-white shadow-xs transition hover:bg-indigo-700 disabled:opacity-50"
                  >
                    {profileSaving ? "Saving & Recalculating..." : "Save Profile & Recalculate Eligibility"}
                  </button>
                </div>
              </form>
            </div>
          )}

          {/* 10. SETTINGS */}
          {section === "settings" && (
            <div className="mx-auto max-w-2xl space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <h2 className="text-sm font-bold text-slate-900 dark:text-white">Appearance</h2>
                <div className="mt-3 flex items-center justify-between">
                  <p className="text-xs text-slate-500 dark:text-slate-400">
                    Switch between light enterprise theme and dark mode.
                  </p>
                  <button
                    type="button"
                    onClick={onToggleTheme}
                    className="inline-flex items-center gap-2 rounded-xl border border-slate-300 px-3.5 py-2 text-xs font-bold text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                  >
                    {isDark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
                    {isDark ? "Switch to Light Mode" : "Switch to Dark Mode"}
                  </button>
                </div>
              </div>

              <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-indigo-600 dark:text-indigo-400" />
                  <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                    Change Password
                  </h2>
                </div>
                <form onSubmit={handleChangePassword} className="mt-3 space-y-3">
                  <input
                    type="password"
                    required
                    aria-label="Current password"
                    value={curPass}
                    onChange={(e) => setCurPass(e.target.value)}
                    placeholder="Current password"
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <input
                    type="password"
                    required
                    aria-label="New strong password"
                    value={newPass}
                    onChange={(e) => setNewPass(e.target.value)}
                    placeholder="New strong password (8+ chars, mixed case, digit, symbol)"
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <button
                    type="submit"
                    disabled={passwordSaving}
                    className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                  >
                    {passwordSaving ? "Updating..." : "Update Password"}
                  </button>
                </form>
              </div>

              <div className="rounded-2xl border border-red-200 bg-red-50/50 p-6 dark:border-red-500/30 dark:bg-red-950/20">
                <h2 className="text-sm font-bold text-red-700 dark:text-red-300">
                  Deactivate Account
                </h2>
                <p className="mt-1 text-xs text-red-600/80 dark:text-red-200/80">
                  Deactivates your login access and revokes all active sessions immediately.
                </p>
                {!showDeactConfirm ? (
                  <button
                    type="button"
                    onClick={() => setShowDeactConfirm(true)}
                    className="mt-3 rounded-xl border border-red-300 bg-white px-3.5 py-2 text-xs font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/10 dark:text-red-200"
                  >
                    Deactivate My Account
                  </button>
                ) : (
                  <form onSubmit={handleDeactivate} className="mt-3 flex flex-wrap gap-2">
                    <input
                      type="password"
                      required
                      aria-label="Confirm your password to deactivate"
                      value={deactPass}
                      onChange={(e) => setDeactPass(e.target.value)}
                      placeholder="Confirm your password"
                      className="flex-1 rounded-xl border border-red-300 bg-white px-3 py-2 text-xs dark:border-red-500/40 dark:bg-slate-900 dark:text-white"
                    />
                    <button
                      type="submit"
                      disabled={deactivating}
                      className="rounded-xl bg-red-600 px-4 py-2 text-xs font-bold text-white hover:bg-red-700 disabled:opacity-50"
                    >
                      {deactivating ? "Deactivating..." : "Confirm Deactivate"}
                    </button>
                  </form>
                )}
              </div>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
