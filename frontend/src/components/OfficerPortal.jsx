import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  BarChart3,
  Briefcase,
  Building2,
  CalendarClock,
  CheckCircle2,
  ClipboardList,
  Copy,
  FileText,
  KeyRound,
  LayoutDashboard,
  LogOut,
  Megaphone,
  Menu,
  Moon,
  RefreshCw,
  Settings,
  ShieldCheck,
  Sun,
  User,
  Users,
  X,
} from "lucide-react";
import BrandLogo from "./BrandLogo.jsx";
import {
  archiveOfficerNotice,
  changePassword,
  createAnnouncement,
  createOfficerInvitation,
  fetchAnnouncements,
  fetchOfficerApplications,
  fetchOfficerDashboard,
  fetchOfficerInvitations,
  fetchOfficerNotices,
  fetchOfficerStudentDetail,
  fetchOfficerStudents,
  isAbortError,
  revokeOfficerInvitation,
} from "../services/agentApi.js";

const NoticeIntelligenceHub = lazy(() => import("./NoticeIntelligenceHub.jsx"));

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

const OFFICER_NAV = [
  { id: "dashboard", path: "/officer/dashboard", label: "Overview", icon: LayoutDashboard },
  { id: "opportunities", path: "/officer/opportunities", label: "Opportunities Management", icon: Briefcase },
  { id: "notices", path: "/officer/notices", label: "Placement Notices", icon: FileText },
  { id: "students", path: "/officer/students", label: "Students", icon: Users },
  { id: "applications", path: "/officer/applications", label: "Applications", icon: ClipboardList },
  { id: "interviews", path: "/officer/interviews", label: "Interview Management", icon: CalendarClock },
  { id: "analytics", path: "/officer/analytics", label: "Placement Analytics", icon: BarChart3 },
  { id: "announcements", path: "/officer/announcements", label: "Announcements", icon: Megaphone },
  { id: "settings", path: "/officer/settings", label: "Institution Settings", icon: Settings },
  { id: "profile", path: "/officer/profile", label: "Profile", icon: User },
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

function resolveOfficerSection(pathname) {
  const clean = (pathname || "/officer/dashboard").toLowerCase();
  if (clean === "/officer/invitations") return "settings";
  const found = OFFICER_NAV.find((n) => n.path === clean);
  return found ? found.id : "dashboard";
}

function formatDateTime(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString();
}

export default function OfficerPortal({
  authIdentity,
  pathname = "/officer/dashboard",
  onNavigate = null,
  onLogout,
  isDark = false,
  onToggleTheme = null,
}) {
  const section = resolveOfficerSection(pathname);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [toast, setToast] = useState(null);

  const [dashboard, setDashboard] = useState(null);
  const [dashLoading, setDashLoading] = useState(true);
  const [dashError, setDashError] = useState("");

  // Student directory state
  const [students, setStudents] = useState([]);
  const [studentsTotal, setStudentsTotal] = useState(0);
  const [studentPage, setStudentPage] = useState(1);
  const [studentFilters, setStudentFilters] = useState({
    search: "",
    branch: "",
    graduation_year: "",
    min_cgpa: "",
    max_backlogs: "",
  });
  const [selectedStudent, setSelectedStudent] = useState(null);
  const [studentsLoading, setStudentsLoading] = useState(false);
  const [studentsError, setStudentsError] = useState("");
  const [loadingStudentId, setLoadingStudentId] = useState(null);

  // Opportunities / notices overview
  const [officerNotices, setOfficerNotices] = useState([]);
  const [noticeStatusFilter, setNoticeStatusFilter] = useState("");
  const [noticesLoading, setNoticesLoading] = useState(false);
  const [noticesError, setNoticesError] = useState("");
  const [archivingNoticeId, setArchivingNoticeId] = useState(null);

  // Institution applications & interviews
  const [appsData, setAppsData] = useState({ items: [], total: 0 });
  const [appsLoading, setAppsLoading] = useState(false);
  const [appsError, setAppsError] = useState("");
  const [appFilterCompany, setAppFilterCompany] = useState("");
  const [appFilterStatus, setAppFilterStatus] = useState("");

  // Announcements
  const [announcements, setAnnouncements] = useState([]);
  const [annLoading, setAnnLoading] = useState(false);
  const [annError, setAnnError] = useState("");
  const [annPublishing, setAnnPublishing] = useState(false);
  const [annTitle, setAnnTitle] = useState("");
  const [annBody, setAnnBody] = useState("");
  const [annPriority, setAnnPriority] = useState("normal");

  // Officer invitations (one-time token shown strictly on creation)
  const [invitations, setInvitations] = useState([]);
  const [invitationsLoading, setInvitationsLoading] = useState(false);
  const [invitationsError, setInvitationsError] = useState("");
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteExpiresDays, setInviteExpiresDays] = useState("7");
  const [latestInvite, setLatestInvite] = useState(null);
  const [inviteCopied, setInviteCopied] = useState(false);
  const [inviteBusy, setInviteBusy] = useState(false);
  const [revokingInviteId, setRevokingInviteId] = useState(null);

  // Officer profile password change
  const [curPass, setCurPass] = useState("");
  const [newPass, setNewPass] = useState("");
  const [passwordSaving, setPasswordSaving] = useState(false);

  const dashAbortRef = useRef(null);
  const studentsAbortRef = useRef(null);
  const studentDetailAbortRef = useRef(null);
  const noticesAbortRef = useRef(null);
  const appsAbortRef = useRef(null);
  const annAbortRef = useRef(null);
  const invitationsAbortRef = useRef(null);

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

  useEffect(
    () => () => {
      dashAbortRef.current?.abort();
      studentsAbortRef.current?.abort();
      studentDetailAbortRef.current?.abort();
      noticesAbortRef.current?.abort();
      appsAbortRef.current?.abort();
      annAbortRef.current?.abort();
      invitationsAbortRef.current?.abort();
    },
    []
  );

  const navClick = (path) => {
    setSidebarOpen(false);
    if (onNavigate) onNavigate(path);
  };

  const loadDashboard = useCallback(async () => {
    dashAbortRef.current?.abort();
    const controller = new AbortController();
    dashAbortRef.current = controller;
    setDashLoading(true);
    setDashError("");
    try {
      const res = await fetchOfficerDashboard({ signal: controller.signal });
      if (dashAbortRef.current !== controller) return;
      setDashboard(res);
    } catch (err) {
      if (isAbortError(err) || dashAbortRef.current !== controller) return;
      setDashError(err.message || "Failed to load officer dashboard.");
    } finally {
      if (dashAbortRef.current === controller) {
        setDashLoading(false);
      }
    }
  }, []);

  const loadStudents = useCallback(
    async (pageNum = 1) => {
      studentsAbortRef.current?.abort();
      const controller = new AbortController();
      studentsAbortRef.current = controller;
      setStudentsLoading(true);
      setStudentsError("");
      try {
        const params = { page: pageNum, page_size: 20 };
        if (studentFilters.search.trim()) params.search = studentFilters.search.trim();
        if (studentFilters.branch.trim()) params.branch = studentFilters.branch.trim();
        if (studentFilters.graduation_year) params.graduation_year = Number(studentFilters.graduation_year);
        if (studentFilters.min_cgpa !== "") params.min_cgpa = Number(studentFilters.min_cgpa);
        if (studentFilters.max_backlogs !== "") params.max_backlogs = Number(studentFilters.max_backlogs);
        const res = await fetchOfficerStudents(params, { signal: controller.signal });
        if (studentsAbortRef.current !== controller) return;
        setStudents(res.items || []);
        setStudentsTotal(res.total || 0);
        setStudentPage(res.page || 1);
      } catch (err) {
        if (isAbortError(err) || studentsAbortRef.current !== controller) return;
        setStudents([]);
        setStudentsError(err.message || "Could not load institution students.");
      } finally {
        if (studentsAbortRef.current === controller) {
          setStudentsLoading(false);
        }
      }
    },
    [studentFilters]
  );

  const loadOfficerNotices = useCallback(async () => {
    noticesAbortRef.current?.abort();
    const controller = new AbortController();
    noticesAbortRef.current = controller;
    setNoticesLoading(true);
    setNoticesError("");
    try {
      const res = await fetchOfficerNotices(
        noticeStatusFilter ? { status: noticeStatusFilter } : {},
        { signal: controller.signal }
      );
      if (noticesAbortRef.current !== controller) return;
      setOfficerNotices(res.items || []);
    } catch (err) {
      if (isAbortError(err) || noticesAbortRef.current !== controller) return;
      setOfficerNotices([]);
      setNoticesError(err.message || "Could not load institution notices.");
    } finally {
      if (noticesAbortRef.current === controller) {
        setNoticesLoading(false);
      }
    }
  }, [noticeStatusFilter]);

  const loadApplications = useCallback(async () => {
    appsAbortRef.current?.abort();
    const controller = new AbortController();
    appsAbortRef.current = controller;
    setAppsLoading(true);
    setAppsError("");
    try {
      const params = {};
      if (appFilterCompany.trim()) params.company = appFilterCompany.trim();
      if (appFilterStatus) params.status = appFilterStatus;
      const res = await fetchOfficerApplications(params, { signal: controller.signal });
      if (appsAbortRef.current !== controller) return;
      setAppsData(res || { items: [], total: 0 });
    } catch (err) {
      if (isAbortError(err) || appsAbortRef.current !== controller) return;
      setAppsData({ items: [], total: 0 });
      setAppsError(err.message || "Could not load institution applications.");
    } finally {
      if (appsAbortRef.current === controller) {
        setAppsLoading(false);
      }
    }
  }, [appFilterCompany, appFilterStatus]);

  const loadAnnouncements = useCallback(async () => {
    annAbortRef.current?.abort();
    const controller = new AbortController();
    annAbortRef.current = controller;
    setAnnLoading(true);
    setAnnError("");
    try {
      const res = await fetchAnnouncements({ signal: controller.signal });
      if (annAbortRef.current !== controller) return;
      setAnnouncements(res.items || []);
    } catch (err) {
      if (isAbortError(err) || annAbortRef.current !== controller) return;
      setAnnouncements([]);
      setAnnError(err.message || "Could not load announcements.");
    } finally {
      if (annAbortRef.current === controller) {
        setAnnLoading(false);
      }
    }
  }, []);

  const loadInvitations = useCallback(async () => {
    invitationsAbortRef.current?.abort();
    const controller = new AbortController();
    invitationsAbortRef.current = controller;
    setInvitationsLoading(true);
    setInvitationsError("");
    try {
      const res = await fetchOfficerInvitations({ signal: controller.signal });
      if (invitationsAbortRef.current !== controller) return;
      setInvitations(res.items || []);
    } catch (err) {
      if (isAbortError(err) || invitationsAbortRef.current !== controller) return;
      setInvitations([]);
      setInvitationsError(err.message || "Could not load officer invitations.");
    } finally {
      if (invitationsAbortRef.current === controller) {
        setInvitationsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (section === "dashboard") loadDashboard();
    if (section === "analytics" && !dashboard) loadDashboard();
    if (section === "opportunities") loadOfficerNotices();
    if (section === "students") loadStudents(1);
    if (section === "applications" || section === "interviews") loadApplications();
    if (section === "announcements") loadAnnouncements();
    if (section === "settings") loadInvitations();
    if (section !== "settings") {
      setLatestInvite(null);
      setInviteCopied(false);
    }
  }, [
    section,
    dashboard,
    loadDashboard,
    loadOfficerNotices,
    loadStudents,
    loadApplications,
    loadAnnouncements,
    loadInvitations,
  ]);

  const interviewRows = useMemo(
    () => (appsData.items || []).filter((a) => INTERVIEW_STAGES.has(a.status)),
    [appsData]
  );

  async function handleSelectStudent(userId) {
    studentDetailAbortRef.current?.abort();
    const controller = new AbortController();
    studentDetailAbortRef.current = controller;
    setLoadingStudentId(userId);
    try {
      const detail = await fetchOfficerStudentDetail(userId, {
        signal: controller.signal,
      });
      if (studentDetailAbortRef.current !== controller) return;
      setSelectedStudent(detail);
    } catch (err) {
      if (isAbortError(err) || studentDetailAbortRef.current !== controller) return;
      showToast(err.message || "Could not load student detail.", "error");
    } finally {
      if (studentDetailAbortRef.current === controller) {
        setLoadingStudentId(null);
      }
    }
  }

  async function handleArchiveNotice(noticeId) {
    if (archivingNoticeId === noticeId) return;
    setArchivingNoticeId(noticeId);
    try {
      await archiveOfficerNotice(noticeId);
      showToast("Notice archived.");
      await loadOfficerNotices();
      await loadDashboard();
    } catch (err) {
      showToast(err.message || "Could not archive notice.", "error");
    } finally {
      setArchivingNoticeId(null);
    }
  }

  async function handlePublishAnnouncement(e) {
    e.preventDefault();
    if (annPublishing) return;
    setAnnPublishing(true);
    try {
      await createAnnouncement({
        title: annTitle.trim(),
        body: annBody.trim(),
        priority: annPriority,
      });
      setAnnTitle("");
      setAnnBody("");
      showToast("Announcement published to your institution.");
      await loadAnnouncements();
    } catch (err) {
      showToast(err.message || "Could not publish announcement.", "error");
    } finally {
      setAnnPublishing(false);
    }
  }

  async function handleCreateInvite(e) {
    e.preventDefault();
    if (inviteBusy) return;
    setLatestInvite(null);
    setInviteCopied(false);
    setInviteBusy(true);
    try {
      const res = await createOfficerInvitation({
        email: inviteEmail.trim(),
        expires_days: Number(inviteExpiresDays || 7),
      });
      setInviteEmail("");
      setLatestInvite({
        invitation_id: res.invitation_id,
        invited_email: res.invited_email,
        institution_code: res.institution_code,
        institution_name: res.institution_name,
        expires_at: res.expires_at,
        invitation_token: res.invitation_token,
      });
      showToast(`One-time invitation issued for ${res.invited_email}. Copy it now!`);
      await loadInvitations();
    } catch (err) {
      showToast(err.message || "Could not issue officer invitation.", "error");
    } finally {
      setInviteBusy(false);
    }
  }

  async function handleCopyInviteToken() {
    if (!latestInvite?.invitation_token) return;
    try {
      await navigator.clipboard.writeText(latestInvite.invitation_token);
      setInviteCopied(true);
      setTimeout(() => setInviteCopied(false), 2500);
    } catch {
      showToast("Please copy the token manually.", "error");
    }
  }

  async function handleRevokeInvite(inv) {
    if (revokingInviteId === inv.invitation_id) return;
    setRevokingInviteId(inv.invitation_id);
    try {
      await revokeOfficerInvitation(inv.invitation_id);
      if (latestInvite?.invitation_id === inv.invitation_id) setLatestInvite(null);
      showToast(`Revoked invitation for ${inv.invited_email}.`);
      await loadInvitations();
    } catch (err) {
      showToast(err.message || "Could not revoke invitation.", "error");
    } finally {
      setRevokingInviteId(null);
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
      showToast(err.message || "Password change failed.", "error");
    } finally {
      setPasswordSaving(false);
    }
  }

  const activeNavMeta =
    OFFICER_NAV.find((n) => n.id === section) || { label: "Placement Officer Dashboard" };
  const totalStageApps = Object.values(dashboard?.application_stage_distribution || {}).reduce(
    (sum, n) => sum + Number(n || 0),
    0
  );

  return (
    <div className="flex min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      {sidebarOpen && (
        <div
          className="fixed inset-0 z-40 bg-slate-900/50 backdrop-blur-xs lg:hidden"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      {/* Left Placement Officer Sidebar */}
      <aside
        aria-label="Placement Officer navigation sidebar"
        className={`fixed inset-y-0 left-0 z-50 flex w-64 flex-col border-r border-slate-200 bg-white transition-transform duration-200 dark:border-slate-800 dark:bg-slate-900 lg:static lg:translate-x-0 ${
          sidebarOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-4 py-4 dark:border-slate-800">
          <BrandLogo
            size="sm"
            subtitle={`Placement Cell · ${authIdentity?.institution?.institution_code || ""}`}
            onClick={() => navClick("/officer/dashboard")}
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
          {OFFICER_NAV.map((item) => {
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
            <p className="truncate text-[11px] font-medium text-emerald-700 dark:text-emerald-400">
              Placement Officer · {authIdentity?.institution?.institution_code}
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

      {/* Main Officer Content Shell */}
      <div className="flex min-w-0 flex-1 flex-col">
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
                {authIdentity?.institution?.institution_name} ({authIdentity?.institution?.institution_code}) · RBAC Scoped
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => navClick("/officer/notices")}
              className="hidden rounded-xl bg-indigo-600 px-3.5 py-2 text-xs font-bold text-white shadow-xs transition hover:bg-indigo-700 sm:inline-flex"
            >
              + Upload Campus Notice
            </button>
            {onToggleTheme && (
              <button
                type="button"
                onClick={onToggleTheme}
                aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
                className="rounded-xl border border-slate-200 p-2 text-slate-600 transition hover:bg-slate-100 dark:border-slate-800 dark:text-slate-300 dark:hover:bg-slate-800"
              >
                {isDark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
              </button>
            )}
          </div>
        </header>

        {authIdentity?.institution?.institution_code === "PP-DEMO" && (
          <div
            role="status"
            className="border-b border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-900 sm:px-6 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
          >
            <strong>Demo Evaluation Workspace (PP-DEMO):</strong> Records labeled{" "}
            <strong>[Sample Demo]</strong> or <strong>(Sample Demo)</strong> are synthetic sample institutional data provided for testing notice review, publishing, student management, applications, and analytics. Strictly isolated from real institutions.
          </div>
        )}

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

        <main className="mx-auto w-full max-w-7xl flex-1 p-4 sm:p-6 lg:p-8">
          {/* 1. OVERVIEW */}
          {section === "dashboard" && (
            <div className="space-y-6">
              {dashLoading ? (
                <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                  {[1, 2, 3, 4].map((i) => (
                    <div
                      key={i}
                      className="h-28 animate-pulse rounded-2xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900"
                    />
                  ))}
                </div>
              ) : dashError ? (
                <div
                  role="alert"
                  className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-red-200 bg-red-50 p-5 text-sm text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                >
                  <span>{dashError}</span>
                  <button
                    type="button"
                    onClick={loadDashboard}
                    className="rounded-xl border border-red-300 bg-white px-3.5 py-1.5 text-xs font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                  >
                    Retry
                  </button>
                </div>
              ) : (
                <>
                  <div className="flex justify-end">
                    <button
                      type="button"
                      aria-label="Refresh officer overview"
                      disabled={dashLoading}
                      onClick={loadDashboard}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-slate-600 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300"
                    >
                      <RefreshCw className={`h-3.5 w-3.5 ${dashLoading ? "animate-spin" : ""}`} />
                      Refresh
                    </button>
                  </div>
                  <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                    {[
                      {
                        label: "Registered Students",
                        val: dashboard?.total_students ?? 0,
                        sub: "active in institution",
                        to: "/officer/students",
                      },
                      {
                        label: "Active Published Drives",
                        val: dashboard?.active_notices_count ?? 0,
                        sub: `${dashboard?.draft_notices_count ?? 0} draft(s) awaiting review`,
                        to: "/officer/opportunities",
                      },
                      {
                        label: "Students Applied",
                        val: dashboard?.students_who_applied_count ?? 0,
                        sub: `${dashboard?.total_applications ?? 0} total application(s)`,
                        to: "/officer/applications",
                      },
                      {
                        label: "Eligible Awaiting Action",
                        val: dashboard?.students_awaiting_action_count ?? 0,
                        sub: "eligible students not yet applied",
                        to: "/officer/analytics",
                      },
                    ].map((kpi) => (
                      <button
                        key={kpi.label}
                        type="button"
                        onClick={() => navClick(kpi.to)}
                        className="rounded-2xl border border-slate-200 bg-white p-5 text-left shadow-xs transition hover:border-indigo-300 hover:shadow-md dark:border-slate-800 dark:bg-slate-900"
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

                  <div className="grid gap-6 lg:grid-cols-2">
                    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                      <div className="flex items-center justify-between">
                        <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                          Upcoming Campus Drives
                        </h2>
                        <button
                          type="button"
                          onClick={() => navClick("/officer/opportunities")}
                          className="text-xs font-bold text-indigo-600 dark:text-indigo-400"
                        >
                          Manage →
                        </button>
                      </div>
                      <div className="mt-3 space-y-2.5">
                        {(dashboard?.upcoming_drives || []).length === 0 ? (
                          <p className="text-xs text-slate-500">
                            No published campus drives with deadlines yet.
                          </p>
                        ) : (
                          dashboard.upcoming_drives.map((d) => (
                            <div
                              key={d.notice_id}
                              className="flex items-center justify-between rounded-xl border border-slate-200/80 bg-slate-50 px-3.5 py-2.5 dark:border-slate-800 dark:bg-slate-800/40"
                            >
                              <div>
                                <p className="text-xs font-bold text-slate-900 dark:text-white">
                                  {d.company_name}
                                </p>
                                <p className="text-[11px] text-slate-500">
                                  {d.role_title || "Placement Role"}
                                </p>
                              </div>
                              <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 font-mono text-[11px] font-bold text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300">
                                {d.deadline_iso}
                              </span>
                            </div>
                          ))
                        )}
                      </div>
                    </div>

                    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                      <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                        Application Stage Distribution
                      </h2>
                      <div className="mt-3 space-y-3">
                        {totalStageApps === 0 ? (
                          <p className="text-xs text-slate-500">
                            No student applications tracked in this institution yet.
                          </p>
                        ) : (
                          Object.entries(dashboard?.application_stage_distribution || {}).map(
                            ([stage, count]) => {
                              const pct = Math.round((Number(count) / totalStageApps) * 100);
                              return (
                                <div key={stage}>
                                  <div className="flex items-center justify-between text-xs">
                                    <span className="font-semibold text-slate-700 dark:text-slate-300">
                                      {stage}
                                    </span>
                                    <span className="font-bold text-slate-900 dark:text-white">
                                      {count} ({pct}%)
                                    </span>
                                  </div>
                                  <div className="mt-1 h-2 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
                                    <div
                                      className="h-full rounded-full bg-indigo-600"
                                      style={{ width: `${pct}%` }}
                                    />
                                  </div>
                                </div>
                              );
                            }
                          )
                        )}
                      </div>
                    </div>
                  </div>
                </>
              )}
            </div>
          )}

          {/* 2. OPPORTUNITIES MANAGEMENT */}
          {section === "opportunities" && (
            <div className="space-y-4">
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                      Institution Opportunities & Drives ({officerNotices.length})
                    </h2>
                    <p className="mt-0.5 text-xs text-slate-500">
                      Review draft, approved/published, and archived campus drives with real eligible student counts.
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <select
                      aria-label="Filter notices by status"
                      value={noticeStatusFilter}
                      onChange={(e) => setNoticeStatusFilter(e.target.value)}
                      className="rounded-xl border border-slate-300 bg-white px-3 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                    >
                      <option value="">All Statuses</option>
                      <option value="approved">Approved / Published</option>
                      <option value="draft_review">Draft Review</option>
                      <option value="archived">Archived</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => navClick("/officer/notices")}
                      className="rounded-xl bg-indigo-600 px-3.5 py-1.5 text-xs font-bold text-white hover:bg-indigo-700"
                    >
                      Upload / Review Notice
                    </button>
                  </div>
                </div>

                {noticesError && (
                  <div
                    role="alert"
                    className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                  >
                    <span>{noticesError}</span>
                    <button
                      type="button"
                      onClick={loadOfficerNotices}
                      className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                    >
                      Retry
                    </button>
                  </div>
                )}

                <div className="mt-4 overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 text-slate-500 dark:border-slate-800">
                      <tr>
                        <th className="py-2 pr-3">Company & Role</th>
                        <th className="py-2 pr-3">Status / Visibility</th>
                        <th className="py-2 pr-3">Eligible Students</th>
                        <th className="py-2 pr-3">Deadline</th>
                        <th className="py-2">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                      {noticesLoading ? (
                        <tr>
                          <td colSpan={5} className="py-8 text-center text-slate-500">
                            Loading institution opportunities...
                          </td>
                        </tr>
                      ) : officerNotices.length === 0 ? (
                        <tr>
                          <td colSpan={5} className="py-8 text-center text-slate-500">
                            No placement notices created yet. Upload one under Placement Notices.
                          </td>
                        </tr>
                      ) : (
                        officerNotices.map((n) => (
                          <tr key={n.notice_id}>
                            <td className="py-3 pr-3">
                              <p className="font-bold text-slate-900 dark:text-white">
                                {n.company_name || n.title}
                              </p>
                              <p className="text-[11px] text-slate-500">{n.role_title || n.title}</p>
                            </td>
                            <td className="py-3 pr-3">
                              <span
                                className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase ${
                                  n.status === "approved"
                                    ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300"
                                    : n.status === "archived"
                                    ? "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400"
                                    : "bg-amber-50 text-amber-800 dark:bg-amber-500/15 dark:text-amber-200"
                                }`}
                              >
                                {n.status}
                              </span>
                            </td>
                            <td className="py-3 pr-3 font-bold text-indigo-600 dark:text-indigo-400">
                              {n.eligible_students_count}
                            </td>
                            <td className="py-3 pr-3 text-slate-600 dark:text-slate-400">
                              {n.deadline_iso || "—"}
                            </td>
                            <td className="py-3">
                              {n.status !== "archived" ? (
                                <button
                                  type="button"
                                  disabled={archivingNoticeId === n.notice_id}
                                  onClick={() => handleArchiveNotice(n.notice_id)}
                                  className="rounded-lg border border-red-200 bg-red-50 px-2.5 py-1 text-[11px] font-bold text-red-700 hover:bg-red-100 disabled:opacity-50 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
                                >
                                  {archivingNoticeId === n.notice_id ? "Archiving..." : "Archive"}
                                </button>
                              ) : (
                                <span className="text-[11px] text-slate-400">Archived</span>
                              )}
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* 3. PLACEMENT NOTICES (Reuses NoticeIntelligenceHub.jsx) */}
          {section === "notices" && (
            <div className="pp-embedded-surface rounded-2xl border border-slate-200 bg-[#0b1222] p-4 shadow-sm sm:p-6 dark:border-slate-800">
              <Suspense fallback={<SectionLoader label="Loading Notice Intelligence Hub..." />}>
                <NoticeIntelligenceHub isOfficer={true} />
              </Suspense>
            </div>
          )}

          {/* 4. STUDENTS DIRECTORY */}
          {section === "students" && (
            <div className="space-y-5">
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                  Institution Student Directory ({studentsTotal})
                </h2>
                <p className="mt-1 text-xs text-slate-500">
                  Strictly scoped to {authIdentity?.institution?.institution_name}. Displays authorized academic & placement fields only.
                </p>

                <div className="mt-4 grid gap-2.5 sm:grid-cols-5">
                  <input
                    type="text"
                    aria-label="Search students by name, ID, or email"
                    value={studentFilters.search}
                    onChange={(e) => setStudentFilters({ ...studentFilters, search: e.target.value })}
                    placeholder="Search name / ID / email"
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <input
                    type="text"
                    aria-label="Filter students by branch"
                    value={studentFilters.branch}
                    onChange={(e) => setStudentFilters({ ...studentFilters, branch: e.target.value })}
                    placeholder="Branch (EE, CSE, ME)"
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <input
                    type="number"
                    aria-label="Filter students by graduation batch"
                    value={studentFilters.graduation_year}
                    onChange={(e) =>
                      setStudentFilters({ ...studentFilters, graduation_year: e.target.value })
                    }
                    placeholder="Batch (2027)"
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <input
                    type="number"
                    step="0.1"
                    aria-label="Filter students by minimum CGPA"
                    value={studentFilters.min_cgpa}
                    onChange={(e) =>
                      setStudentFilters({ ...studentFilters, min_cgpa: e.target.value })
                    }
                    placeholder="Min CGPA"
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <button
                    type="button"
                    disabled={studentsLoading}
                    onClick={() => loadStudents(1)}
                    className="rounded-xl bg-indigo-600 px-3 py-2 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                  >
                    {studentsLoading ? "Filtering..." : "Apply Filters"}
                  </button>
                </div>

                {studentsError && (
                  <div
                    role="alert"
                    className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                  >
                    <span>{studentsError}</span>
                    <button
                      type="button"
                      onClick={() => loadStudents(studentPage)}
                      className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                    >
                      Retry
                    </button>
                  </div>
                )}

                <div className="mt-4 overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 text-slate-500 dark:border-slate-800">
                      <tr>
                        <th className="py-2 pr-3">Student</th>
                        <th className="py-2 pr-3">ID</th>
                        <th className="py-2 pr-3">Degree / Branch</th>
                        <th className="py-2 pr-3">Batch</th>
                        <th className="py-2 pr-3">CGPA</th>
                        <th className="py-2 pr-3">Backlogs</th>
                        <th className="py-2 pr-3">Apps</th>
                        <th className="py-2">Inspect</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                      {studentsLoading ? (
                        <tr>
                          <td colSpan={8} className="py-8 text-center text-slate-500">
                            Loading institution students...
                          </td>
                        </tr>
                      ) : students.length === 0 ? (
                        <tr>
                          <td colSpan={8} className="py-8 text-center text-slate-500">
                            No students match the current filters.
                          </td>
                        </tr>
                      ) : (
                        students.map((st) => (
                          <tr key={st.user_id}>
                            <td className="py-2.5 pr-3">
                              <p className="font-bold text-slate-900 dark:text-white">{st.full_name}</p>
                              <p className="text-[11px] text-slate-500">{st.email}</p>
                            </td>
                            <td className="py-2.5 pr-3">{st.student_identifier || "—"}</td>
                            <td className="py-2.5 pr-3">
                              {st.degree || "—"} · {st.branch || "—"}
                            </td>
                            <td className="py-2.5 pr-3">{st.graduation_year || "—"}</td>
                            <td className="py-2.5 pr-3 font-bold">{st.cgpa ?? "—"}</td>
                            <td className="py-2.5 pr-3">{st.active_backlogs ?? "—"}</td>
                            <td className="py-2.5 pr-3">{st.applications_count}</td>
                            <td className="py-2.5">
                              <button
                                type="button"
                                disabled={loadingStudentId === st.user_id}
                                onClick={() => handleSelectStudent(st.user_id)}
                                className="rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-[11px] font-bold text-indigo-700 hover:bg-indigo-100 disabled:opacity-50 dark:border-indigo-500/30 dark:bg-indigo-500/15 dark:text-indigo-300"
                              >
                                {loadingStudentId === st.user_id ? "Loading..." : "Eligibility →"}
                              </button>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>

                {studentsTotal > 20 && (
                  <div className="mt-4 flex items-center justify-between text-xs text-slate-500">
                    <span>Page {studentPage}</span>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        disabled={studentPage <= 1}
                        onClick={() => loadStudents(studentPage - 1)}
                        className="rounded-lg border border-slate-300 px-3 py-1 disabled:opacity-40 dark:border-slate-700"
                      >
                        Previous
                      </button>
                      <button
                        type="button"
                        disabled={studentPage * 20 >= studentsTotal}
                        onClick={() => loadStudents(studentPage + 1)}
                        className="rounded-lg border border-slate-300 px-3 py-1 disabled:opacity-40 dark:border-slate-700"
                      >
                        Next
                      </button>
                    </div>
                  </div>
                )}
              </div>

              {selectedStudent && (
                <div className="rounded-2xl border border-indigo-200 bg-white p-5 shadow-xs dark:border-indigo-500/30 dark:bg-slate-900">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                        {selectedStudent.student?.full_name} — Eligibility Overview
                      </h3>
                      <p className="text-xs text-slate-500">
                        {selectedStudent.student?.email} · {selectedStudent.profile?.branch} · CGPA{" "}
                        {selectedStudent.profile?.cgpa ?? "—"}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => setSelectedStudent(null)}
                      className="text-xs font-semibold text-slate-500 hover:text-slate-900 dark:hover:text-white"
                    >
                      Close ✕
                    </button>
                  </div>
                  <div className="mt-3 grid gap-2.5 sm:grid-cols-2">
                    {(selectedStudent.eligibility_overview || []).map((ev) => (
                      <div
                        key={ev.notice_id}
                        className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs dark:border-slate-800 dark:bg-slate-800/40"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-bold text-slate-900 dark:text-white">
                            {ev.company_name}
                          </span>
                          <span className="font-bold uppercase text-indigo-600 dark:text-indigo-400">
                            {ev.verdict}
                          </span>
                        </div>
                        <p className="mt-1 text-[11px] text-slate-500">{ev.explanation}</p>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* 5. APPLICATIONS */}
          {section === "applications" && (
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                  Institution Student Applications ({appsData.total || 0})
                </h2>
                <div className="flex flex-wrap gap-2">
                  <input
                    type="text"
                    aria-label="Filter applications by company"
                    value={appFilterCompany}
                    onChange={(e) => setAppFilterCompany(e.target.value)}
                    placeholder="Filter company..."
                    className="rounded-xl border border-slate-300 bg-white px-3 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <input
                    type="text"
                    aria-label="Filter applications by stage"
                    value={appFilterStatus}
                    onChange={(e) => setAppFilterStatus(e.target.value)}
                    placeholder="Filter stage..."
                    className="rounded-xl border border-slate-300 bg-white px-3 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <button
                    type="button"
                    disabled={appsLoading}
                    onClick={loadApplications}
                    className="rounded-xl bg-indigo-600 px-3.5 py-1.5 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                  >
                    {appsLoading ? "Filtering..." : "Filter"}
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

              <div className="mt-4 overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 text-slate-500 dark:border-slate-800">
                    <tr>
                      <th className="py-2 pr-3">Student</th>
                      <th className="py-2 pr-3">Branch / CGPA</th>
                      <th className="py-2 pr-3">Company</th>
                      <th className="py-2 pr-3">Role</th>
                      <th className="py-2">Stage</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                    {appsLoading ? (
                      <tr>
                        <td colSpan={5} className="py-8 text-center text-slate-500">
                          Loading applications...
                        </td>
                      </tr>
                    ) : (appsData.items || []).length === 0 ? (
                      <tr>
                        <td colSpan={5} className="py-8 text-center text-slate-500">
                          No applications tracked in this institution yet.
                        </td>
                      </tr>
                    ) : (
                      appsData.items.map((a) => (
                        <tr key={a.id}>
                          <td className="py-2.5 pr-3 font-bold text-slate-900 dark:text-white">
                            {a.student_name}
                          </td>
                          <td className="py-2.5 pr-3 text-slate-500">
                            {a.student_branch || "—"} · {a.student_cgpa ?? "—"}
                          </td>
                          <td className="py-2.5 pr-3 font-semibold">{a.company}</td>
                          <td className="py-2.5 pr-3 text-slate-600 dark:text-slate-300">{a.role}</td>
                          <td className="py-2.5">
                            <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-[11px] font-bold text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300">
                              {a.status}
                            </span>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* 6. INTERVIEW MANAGEMENT */}
          {section === "interviews" && (
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
              <div className="flex items-center justify-between gap-2">
                <div>
                  <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                    Active Assessment & Interview Candidates ({interviewRows.length})
                  </h2>
                  <p className="mt-0.5 text-xs text-slate-500">
                    Candidates currently in Online Assessment, Shortlisted, or Interview rounds across your institution.
                  </p>
                </div>
                <button
                  type="button"
                  aria-label="Refresh interview candidates"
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
                  Loading interview candidates...
                </p>
              ) : interviewRows.length === 0 ? (
                <div className="mt-4 rounded-xl border border-dashed border-slate-200 p-10 text-center text-xs text-slate-500 dark:border-slate-800">
                  No students are currently in Assessment or Interview stages.
                </div>
              ) : (
                <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  {interviewRows.map((row) => (
                    <div
                      key={row.id}
                      className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-xs dark:border-slate-800 dark:bg-slate-800/40"
                    >
                      <p className="font-bold text-slate-900 dark:text-white">{row.student_name}</p>
                      <p className="text-[11px] text-slate-500">
                        {row.student_branch || "—"} · CGPA {row.student_cgpa ?? "—"}
                      </p>
                      <p className="mt-2 font-semibold text-indigo-700 dark:text-indigo-300">
                        {row.company} — {row.role}
                      </p>
                      <span className="mt-2 inline-flex rounded-full bg-indigo-100 px-2.5 py-0.5 text-[10px] font-bold text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200">
                        {row.status}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* 7. PLACEMENT ANALYTICS */}
          {section === "analytics" && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                      Per-Drive Deterministic Eligibility Breakdown
                    </h2>
                    <p className="mt-1 text-xs text-slate-500">
                      Computed directly from persisted student profiles and published notices in{" "}
                      {authIdentity?.institution?.institution_name}.
                    </p>
                  </div>
                  <button
                    type="button"
                    aria-label="Refresh analytics"
                    disabled={dashLoading}
                    onClick={loadDashboard}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-600 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:text-slate-300"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${dashLoading ? "animate-spin" : ""}`} />
                    Refresh
                  </button>
                </div>

                {dashError && (
                  <div
                    role="alert"
                    className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                  >
                    <span>{dashError}</span>
                    <button
                      type="button"
                      onClick={loadDashboard}
                      className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                    >
                      Retry
                    </button>
                  </div>
                )}

                <div className="mt-4 overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 text-slate-500 dark:border-slate-800">
                      <tr>
                        <th className="py-2 pr-3">Company & Role</th>
                        <th className="py-2 pr-3">Eligible</th>
                        <th className="py-2 pr-3">Cond. Eligible</th>
                        <th className="py-2 pr-3">Clarification</th>
                        <th className="py-2 pr-3">Not Eligible</th>
                        <th className="py-2">Applied</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                      {(dashboard?.opportunity_eligibility || []).length === 0 ? (
                        <tr>
                          <td colSpan={6} className="py-8 text-center text-slate-500">
                            Publish an institution notice to inspect eligibility analytics.
                          </td>
                        </tr>
                      ) : (
                        dashboard.opportunity_eligibility.map((op) => (
                          <tr key={op.notice_id}>
                            <td className="py-2.5 pr-3">
                              <p className="font-bold text-slate-900 dark:text-white">
                                {op.company_name}
                              </p>
                              <p className="text-[11px] text-slate-500">{op.role_title || "—"}</p>
                            </td>
                            <td className="py-2.5 pr-3 font-bold text-emerald-600 dark:text-emerald-400">
                              {op.eligible_students}
                            </td>
                            <td className="py-2.5 pr-3 font-bold text-sky-600 dark:text-sky-400">
                              {op.conditionally_eligible_students}
                            </td>
                            <td className="py-2.5 pr-3 font-bold text-amber-600 dark:text-amber-300">
                              {op.needs_clarification_students}
                            </td>
                            <td className="py-2.5 pr-3 font-bold text-red-600 dark:text-red-400">
                              {op.not_eligible_students}
                            </td>
                            <td className="py-2.5 font-bold text-indigo-600 dark:text-indigo-400">
                              {op.applied_students}
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* 8. ANNOUNCEMENTS */}
          {section === "announcements" && (
            <div className="mx-auto max-w-3xl rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900">
              <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                Publish Campus Announcement
              </h2>
              <p className="mt-1 text-xs text-slate-500">
                Visible strictly to students and officers in {authIdentity?.institution?.institution_name}.
              </p>
              <form onSubmit={handlePublishAnnouncement} className="mt-4 space-y-3">
                <input
                  type="text"
                  required
                  aria-label="Announcement title"
                  value={annTitle}
                  onChange={(e) => setAnnTitle(e.target.value)}
                  placeholder="Announcement title"
                  className="w-full rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                />
                <textarea
                  required
                  rows={3}
                  aria-label="Announcement body"
                  value={annBody}
                  onChange={(e) => setAnnBody(e.target.value)}
                  placeholder="Drive update, pre-placement talk details, or schedule change..."
                  className="w-full rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                />
                <div className="flex items-center gap-3">
                  <select
                    aria-label="Announcement priority"
                    value={annPriority}
                    onChange={(e) => setAnnPriority(e.target.value)}
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  >
                    <option value="normal">Normal</option>
                    <option value="high">High</option>
                    <option value="urgent">Urgent</option>
                  </select>
                  <button
                    type="submit"
                    disabled={annPublishing}
                    className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                  >
                    {annPublishing ? "Publishing..." : "Publish Announcement"}
                  </button>
                </div>
              </form>

              {annError && (
                <div
                  role="alert"
                  className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                >
                  <span>{annError}</span>
                  <button
                    type="button"
                    onClick={loadAnnouncements}
                    className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                  >
                    Retry
                  </button>
                </div>
              )}

              <div className="mt-6 space-y-2.5">
                {annLoading ? (
                  <p className="py-6 text-center text-xs text-slate-500">
                    Loading announcements...
                  </p>
                ) : announcements.length === 0 ? (
                  <p className="text-xs text-slate-500">No announcements published yet.</p>
                ) : (
                  announcements.map((a) => (
                    <div
                      key={a.announcement_id}
                      className="rounded-xl border border-slate-200 bg-slate-50 p-3.5 text-xs dark:border-slate-800 dark:bg-slate-800/40"
                    >
                      <p className="font-bold text-slate-900 dark:text-white">{a.title}</p>
                      <p className="mt-1 text-slate-600 dark:text-slate-300">{a.body}</p>
                    </div>
                  ))
                )}
              </div>
            </div>
          )}

          {/* 9. INSTITUTION SETTINGS & OFFICER INVITATIONS */}
          {section === "settings" && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex items-center gap-2.5">
                  <Building2 className="h-5 w-5 text-indigo-600 dark:text-indigo-400" />
                  <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                    Institution Profile
                  </h2>
                </div>
                <div className="mt-4 grid gap-4 text-xs sm:grid-cols-3">
                  <div className="rounded-xl bg-slate-50 p-3 dark:bg-slate-800/50">
                    <p className="text-slate-500">Institution Name</p>
                    <p className="mt-1 font-bold text-slate-900 dark:text-white">
                      {authIdentity?.institution?.institution_name}
                    </p>
                  </div>
                  <div className="rounded-xl bg-slate-50 p-3 dark:bg-slate-800/50">
                    <p className="text-slate-500">Institution Code</p>
                    <p className="mt-1 font-mono font-bold text-indigo-600 dark:text-indigo-400">
                      {authIdentity?.institution?.institution_code}
                    </p>
                  </div>
                  <div className="rounded-xl bg-slate-50 p-3 dark:bg-slate-800/50">
                    <p className="text-slate-500">Email Domain</p>
                    <p className="mt-1 font-bold text-slate-900 dark:text-white">
                      {authIdentity?.institution?.email_domain || "Not restricted"}
                    </p>
                  </div>
                </div>
              </div>

              <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <div className="flex items-center gap-2">
                  <KeyRound className="h-4 w-4 text-indigo-600 dark:text-indigo-400" />
                  <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                    Invite Additional Placement Officers
                  </h2>
                </div>
                <p className="mt-1 text-xs text-slate-500">
                  Issues a single-use, time-limited invitation token strictly scoped to{" "}
                  {authIdentity?.institution?.institution_code}. Only its SHA-256 hash is stored in PostgreSQL.
                </p>

                <form onSubmit={handleCreateInvite} className="mt-4 grid gap-3 sm:grid-cols-4">
                  <input
                    type="email"
                    required
                    aria-label="Co-officer email address"
                    value={inviteEmail}
                    onChange={(e) => setInviteEmail(e.target.value)}
                    placeholder="co-officer@campus.edu"
                    className="rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-xs sm:col-span-2 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  />
                  <select
                    aria-label="Invitation validity"
                    value={inviteExpiresDays}
                    onChange={(e) => setInviteExpiresDays(e.target.value)}
                    className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  >
                    <option value="1">1 day</option>
                    <option value="3">3 days</option>
                    <option value="7">7 days (Recommended)</option>
                    <option value="14">14 days</option>
                    <option value="30">30 days</option>
                  </select>
                  <button
                    type="submit"
                    disabled={inviteBusy}
                    className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                  >
                    {inviteBusy ? "Generating..." : "Generate Token"}
                  </button>
                </form>

                {latestInvite && (
                  <div className="mt-4 rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-950 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-100">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="font-extrabold uppercase tracking-wider">
                        One-Time Invitation Token — Shown Once Only
                      </p>
                      <div className="flex gap-2">
                        <button
                          type="button"
                          onClick={handleCopyInviteToken}
                          className="inline-flex items-center gap-1 rounded-lg bg-amber-500 px-3 py-1 text-[11px] font-bold text-slate-950 hover:bg-amber-400"
                        >
                          <Copy className="h-3 w-3" />
                          {inviteCopied ? "Copied!" : "Copy Token"}
                        </button>
                        <button
                          type="button"
                          onClick={() => setLatestInvite(null)}
                          className="rounded-lg border border-amber-400 px-2.5 py-1 text-[11px] font-semibold"
                        >
                          Hide
                        </button>
                      </div>
                    </div>
                    <div className="mt-2 select-all rounded-lg border border-amber-300 bg-white p-2.5 font-mono text-xs text-slate-900 break-all dark:border-amber-500/30 dark:bg-slate-950 dark:text-white">
                      {latestInvite.invitation_token}
                    </div>
                    <p className="mt-2 text-[11px]">
                      <strong>Invited:</strong> {latestInvite.invited_email} ·{" "}
                      <strong>Expires:</strong> {formatDateTime(latestInvite.expires_at)}
                    </p>
                  </div>
                )}

                {invitationsError && (
                  <div
                    role="alert"
                    className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200"
                  >
                    <span>{invitationsError}</span>
                    <button
                      type="button"
                      onClick={loadInvitations}
                      className="rounded-lg border border-red-300 bg-white px-3 py-1 font-bold text-red-700 hover:bg-red-50 dark:border-red-500/40 dark:bg-red-500/15 dark:text-red-200"
                    >
                      Retry
                    </button>
                  </div>
                )}

                <div className="mt-5 overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 text-slate-500 dark:border-slate-800">
                      <tr>
                        <th className="py-2 pr-3">Invited Email</th>
                        <th className="py-2 pr-3">Issued By</th>
                        <th className="py-2 pr-3">Status</th>
                        <th className="py-2 pr-3">Expires</th>
                        <th className="py-2">Action</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                      {invitationsLoading ? (
                        <tr>
                          <td colSpan={5} className="py-6 text-center text-slate-500">
                            Loading invitations...
                          </td>
                        </tr>
                      ) : invitations.length === 0 ? (
                        <tr>
                          <td colSpan={5} className="py-6 text-center text-slate-500">
                            No officer invitations issued yet.
                          </td>
                        </tr>
                      ) : (
                        invitations.map((inv) => {
                          const st =
                            inv.status ||
                            (inv.accepted_at ? "accepted" : inv.revoked_at ? "revoked" : "pending");
                          return (
                            <tr key={inv.invitation_id}>
                              <td className="py-2.5 pr-3 font-semibold text-slate-900 dark:text-white">
                                {inv.invited_email}
                              </td>
                              <td className="py-2.5 pr-3 text-slate-500">
                                {inv.invited_by_name || "Institution Bootstrap"}
                              </td>
                              <td className="py-2.5 pr-3 font-bold uppercase text-indigo-600 dark:text-indigo-400">
                                {st}
                              </td>
                              <td className="py-2.5 pr-3 text-slate-500">
                                {formatDateTime(inv.expires_at)}
                              </td>
                              <td className="py-2.5">
                                {st === "pending" ? (
                                  <button
                                    type="button"
                                    disabled={revokingInviteId === inv.invitation_id}
                                    onClick={() => handleRevokeInvite(inv)}
                                    className="rounded-lg border border-red-200 bg-red-50 px-2.5 py-1 text-[11px] font-bold text-red-700 hover:bg-red-100 disabled:opacity-50 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
                                  >
                                    {revokingInviteId === inv.invitation_id ? "Revoking..." : "Revoke"}
                                  </button>
                                ) : (
                                  <span className="text-[11px] text-slate-400">{st}</span>
                                )}
                              </td>
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* 10. PROFILE & SECURITY */}
          {section === "profile" && (
            <div className="mx-auto max-w-2xl space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900">
                <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                  Officer Account Details
                </h2>
                <div className="mt-3 space-y-1.5 text-xs text-slate-600 dark:text-slate-300">
                  <p>
                    <strong>Name:</strong> {authIdentity?.user?.full_name}
                  </p>
                  <p>
                    <strong>Email:</strong> {authIdentity?.user?.email}
                  </p>
                  <p>
                    <strong>Role:</strong> {authIdentity?.membership?.role}
                  </p>
                  <p>
                    <strong>Institution:</strong> {authIdentity?.institution?.institution_name} (
                    {authIdentity?.institution?.institution_code})
                  </p>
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
                    placeholder="New strong password (8+ chars)"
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
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
