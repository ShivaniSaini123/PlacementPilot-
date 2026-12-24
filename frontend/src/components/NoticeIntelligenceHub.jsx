import { useCallback, useEffect, useRef, useState } from "react";
import {
  appendApplicationEvent,
  archiveOfficerNotice,
  createActionTask,
  createOrUpdateApplication,
  deleteActionTask,
  evaluateNotice,
  fetchActionTasks,
  fetchApplicationsWithTimeline,
  fetchNoticeDetail,
  generateNoticeActionPlan,
  isAbortError,
  listNotices,
  reviewNotice,
  updateActionTask,
  uploadNoticeFile,
  uploadNoticeText,
} from "../services/agentApi.js";
import {
  resolveReviewCompensation,
  updateReviewCtcField,
} from "../utils/noticeReviewHelpers.js";

const OPPORTUNITY_TYPE_OPTIONS = [
  { value: "ON_CAMPUS", label: "On-Campus" },
  { value: "POOL_CAMPUS", label: "Pool-Campus" },
  { value: "OFF_CAMPUS", label: "Off-Campus" },
  { value: "UNKNOWN", label: "Unknown (Needs Review)" },
];

function formatOpportunityType(value) {
  const found = OPPORTUNITY_TYPE_OPTIONS.find((opt) => opt.value === value);
  return found ? found.label : value || "Unknown";
}

const APPLICATION_STAGES = [
  "Interested",
  "Applied",
  "Assessment Scheduled",
  "Assessment Completed",
  "Shortlisted",
  "Interview Scheduled",
  "Interview Completed",
  "Rejected",
  "Offered",
  "Accepted",
];

function formatDate(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString();
}

function getVerdictStyle(verdict) {
  switch (verdict) {
    case "eligible":
      return "border-emerald-400/30 bg-emerald-500/15 text-emerald-300";
    case "not_eligible":
      return "border-red-400/30 bg-red-500/15 text-red-300";
    case "conditionally_eligible":
      return "border-sky-400/30 bg-sky-500/15 text-sky-300";
    case "needs_clarification":
      return "border-amber-400/30 bg-amber-500/15 text-amber-300";
    default:
      return "border-slate-600 bg-slate-800 text-slate-300";
  }
}

function getFieldStatusBadge(status) {
  switch (status) {
    case "Confirmed":
      return "border-emerald-500/30 bg-emerald-500/10 text-emerald-300";
    case "Conflicting":
      return "border-red-500/30 bg-red-500/10 text-red-300";
    case "Ambiguous":
      return "border-amber-500/30 bg-amber-500/10 text-amber-300";
    case "Unverified":
      return "border-sky-500/30 bg-sky-500/10 text-sky-300";
    default:
      return "border-slate-700 bg-slate-800/80 text-slate-400";
  }
}

function fval(structured, sec, key) {
  const item = structured?.[sec]?.[key];
  if (item && typeof item === "object" && "value" in item) return item.value;
  return item ?? null;
}

function fmeta(structured, sec, key) {
  const item = structured?.[sec]?.[key];
  if (item && typeof item === "object" && "status" in item) return item;
  return { value: null, status: "Missing", confidence: 0 };
}

function toListString(val) {
  return Array.isArray(val) ? val.join(", ") : val ? String(val) : "";
}

function parseListString(str) {
  const arr = String(str || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  return arr.length ? arr : null;
}

export default function NoticeIntelligenceHub({ isOfficer = false } = {}) {
  const [section, setSection] = useState("upload"); // upload | review | details | eligibility | tasks | timeline

  // Notice list & selected notice
  const [notices, setNotices] = useState([]);
  const [selectedNotice, setSelectedNotice] = useState(null);
  const [loadingNotice, setLoadingNotice] = useState(false);

  // Upload state
  const [uploadMode, setUploadMode] = useState("pdf"); // pdf | text
  const [pdfFile, setPdfFile] = useState(null);
  const [noticeTitle, setNoticeTitle] = useState("");
  const [pastedText, setPastedText] = useState("");
  const [sourceType, setSourceType] = useState("pasted_text");
  const [uploading, setUploading] = useState(false);

  // Editable review state
  const [reviewForm, setReviewForm] = useState(null);
  const [savingReview, setSavingReview] = useState(false);
  const [archivingNotice, setArchivingNotice] = useState(false);

  // Ad-hoc branch evaluation
  const [branchOverride, setBranchOverride] = useState("");
  const [adHocEval, setAdHocEval] = useState(null);
  const [evaluating, setEvaluating] = useState(false);

  // Action plan tasks
  const [tasks, setTasks] = useState([]);
  const [taskCompanyFilter, setTaskCompanyFilter] = useState("");
  const [taskOverdueOnly, setTaskOverdueOnly] = useState(false);
  const [newTaskTitle, setNewTaskTitle] = useState("");
  const [newTaskCompany, setNewTaskCompany] = useState("");
  const [newTaskDue, setNewTaskDue] = useState("");
  const [newTaskPriority, setNewTaskPriority] = useState("medium");
  const [addingTask, setAddingTask] = useState(false);
  const detailAbortRef = useRef(null);

  // Application memory & timeline
  const [applications, setApplications] = useState([]);
  const [appForm, setAppForm] = useState({
    company: "",
    role: "",
    status: "Interested",
    deadline: "",
    notes: "",
  });
  const [eventDrafts, setEventDrafts] = useState({});

  const [error, setError] = useState("");
  const [banner, setBanner] = useState("");

  const refreshNotices = useCallback(async ({ signal } = {}) => {
    try {
      const res = await listNotices({}, { signal });
      if (signal?.aborted) return;
      setNotices(res.items || []);
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err.message || "Could not load notices.");
    }
  }, []);

  const refreshTasks = useCallback(async ({ signal } = {}) => {
    try {
      const res = await fetchActionTasks(
        {
          company: taskCompanyFilter || undefined,
          overdue_only: taskOverdueOnly ? "true" : undefined,
        },
        { signal }
      );
      if (signal?.aborted) return;
      setTasks(res.items || []);
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err.message || "Could not load action tasks.");
    }
  }, [taskCompanyFilter, taskOverdueOnly]);

  const refreshApplications = useCallback(async ({ signal } = {}) => {
    try {
      const res = await fetchApplicationsWithTimeline({}, { signal });
      if (signal?.aborted) return;
      setApplications(res.items || []);
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err.message || "Could not load applications.");
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    refreshNotices({ signal: controller.signal });
    return () => {
      controller.abort();
      if (detailAbortRef.current) detailAbortRef.current.abort();
    };
  }, [refreshNotices]);

  useEffect(() => {
    if (isOfficer || section !== "tasks") return undefined;
    const controller = new AbortController();
    refreshTasks({ signal: controller.signal });
    return () => controller.abort();
  }, [isOfficer, section, refreshTasks]);

  useEffect(() => {
    if (isOfficer || section !== "timeline") return undefined;
    const controller = new AbortController();
    refreshApplications({ signal: controller.signal });
    return () => controller.abort();
  }, [isOfficer, section, refreshApplications]);

  function hydrateReviewForm(detail) {
    const sd = detail?.structured_data || {};
    const rawOppType = String(
      detail.opportunity_type || fval(sd, "opportunity", "opportunity_type") || "UNKNOWN"
    )
      .trim()
      .toUpperCase()
      .replace(/-/g, "_");
    const validOppType = OPPORTUNITY_TYPE_OPTIONS.some((opt) => opt.value === rawOppType)
      ? rawOppType
      : "UNKNOWN";
    const roleTitlesArr = fval(sd, "opportunity", "role_titles");
    const hydratedRoleTitle =
      Array.isArray(roleTitlesArr) && roleTitlesArr.length > 0
        ? roleTitlesArr.join(", ")
        : detail.role_title || fval(sd, "opportunity", "role_title") || "";
    const toNumStr = (sec, key) => {
      const v = fval(sd, sec, key);
      return v !== null && v !== undefined ? String(v) : "";
    };
    setReviewForm({
      title: detail.title || "",
      company_name: detail.company_name || fval(sd, "company", "company_name") || "",
      role_title: hydratedRoleTitle,
      opportunity_type: validOppType,
      employment_type: fval(sd, "opportunity", "employment_type") || "",
      work_location: fval(sd, "opportunity", "work_location") || "",
      work_mode: fval(sd, "opportunity", "work_mode") || "",
      degree_requirements: toListString(fval(sd, "eligibility", "degree_requirements")),
      eligible_branches: toListString(fval(sd, "eligibility", "eligible_branches")),
      excluded_branches: toListString(fval(sd, "eligibility", "excluded_branches")),
      cgpa_cutoff: toNumStr("eligibility", "cgpa_cutoff"),
      min_percentage_cutoff: toNumStr("eligibility", "min_percentage_cutoff"),
      min_class_10_percentage: toNumStr("eligibility", "min_class_10_percentage"),
      min_class_12_percentage: toNumStr("eligibility", "min_class_12_percentage"),
      graduation_year: toListString(fval(sd, "eligibility", "graduation_year")),
      max_active_backlogs: toNumStr("eligibility", "max_active_backlogs"),
      max_historical_backlogs: toNumStr("eligibility", "max_historical_backlogs"),
      max_education_gap_years: toNumStr("eligibility", "max_education_gap_years"),
      monthly_stipend_inr: toNumStr("compensation", "monthly_stipend_inr"),
      annual_ctc_lpa: toNumStr("compensation", "annual_ctc_lpa"),
      annual_ctc_min_lpa: toNumStr("compensation", "annual_ctc_min_lpa"),
      annual_ctc_max_lpa: toNumStr("compensation", "annual_ctc_max_lpa"),
      base_salary_lpa: toNumStr("compensation", "base_salary_lpa"),
      application_deadline: fval(sd, "recruitment", "application_deadline") || "",
      deadline_iso: detail.deadline_iso || "",
      registration_link: fval(sd, "recruitment", "registration_link") || "",
      selection_rounds: toListString(fval(sd, "recruitment", "selection_rounds")),
      required_documents: toListString(fval(sd, "recruitment", "required_documents")),
      resolve_conflicts: false,
    });
  }

  async function openNotice(noticeId, targetSection = "review") {
    if (detailAbortRef.current) detailAbortRef.current.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    setLoadingNotice(true);
    setError("");
    setAdHocEval(null);
    try {
      const detail = await fetchNoticeDetail(noticeId, {
        signal: controller.signal,
      });
      if (detailAbortRef.current !== controller) return;
      setSelectedNotice(detail);
      hydrateReviewForm(detail);
      const editable = isOfficer || detail?.visibility === "private_student";
      setSection(targetSection === "review" && !editable ? "eligibility" : targetSection);
    } catch (err) {
      if (isAbortError(err) || detailAbortRef.current !== controller) return;
      setError(err.message || "Could not load notice.");
    } finally {
      if (detailAbortRef.current === controller) {
        setLoadingNotice(false);
      }
    }
  }

  async function handleUploadSubmit(event) {
    event.preventDefault();
    setError("");
    setBanner("");

    if (uploadMode === "pdf") {
      if (!pdfFile) {
        setError("Please select a PDF or TXT placement notice file.");
        return;
      }
      if (pdfFile.size > 10 * 1024 * 1024) {
        setError("File exceeds the 10 MB upload limit.");
        return;
      }
    } else if (pastedText.trim().length < 10) {
      setError("Please paste at least 10 characters of notice, email, or announcement text.");
      return;
    }

    setUploading(true);
    try {
      const res =
        uploadMode === "pdf"
          ? await uploadNoticeFile(pdfFile, noticeTitle)
          : await uploadNoticeText({
              text: pastedText,
              source_type: sourceType,
              title: noticeTitle || undefined,
            });
      setSelectedNotice(res.notice);
      hydrateReviewForm(res.notice);
      await refreshNotices();
      setBanner(
        res.duplicate
          ? "Duplicate upload detected — opened the existing notice record for review."
          : res.warnings?.length
          ? `Notice extracted with warnings: ${res.warnings.join(" ")}`
          : "Notice extracted! Please review fields, resolve any highlights, and approve."
      );
      setSection("review");
      setPdfFile(null);
      setPastedText("");
      setNoticeTitle("");
    } catch (err) {
      setError(err.message || "Failed to process uploaded notice.");
    } finally {
      setUploading(false);
    }
  }

  async function handleSaveReview({ approve = false } = {}) {
    if (!selectedNotice || !reviewForm) return;
    setSavingReview(true);
    setError("");
    setBanner("");

    const sd = structuredClone(selectedNotice.structured_data || {});
    const setField = (sec, key, val) => {
      if (!sd[sec]) sd[sec] = {};
      const prev = sd[sec][key] || {};
      const empty = val === null || val === undefined || val === "" || (Array.isArray(val) && val.length === 0);
      sd[sec][key] = {
        ...prev,
        value: empty ? null : val,
        status: empty ? "Missing" : approve ? "Confirmed" : "Unverified",
        confidence: empty ? 0 : Math.max(prev.confidence || 0.85, 0.9),
      };
    };

    const parseOptionalNum = (raw) => {
      const s = String(raw ?? "").trim();
      if (s === "") return null;
      const num = Number(s);
      return Number.isFinite(num) ? num : null;
    };

    const roleTitlesParsed = parseListString(reviewForm.role_title);
    setField("company", "company_name", reviewForm.company_name.trim() || null);
    setField("opportunity", "role_title", roleTitlesParsed ? roleTitlesParsed.join(", ").slice(0, 255) : null);
    setField("opportunity", "role_titles", roleTitlesParsed);
    setField("opportunity", "employment_type", reviewForm.employment_type.trim() || null);
    setField("opportunity", "work_location", reviewForm.work_location.trim() || null);
    setField("opportunity", "work_mode", reviewForm.work_mode.trim() || null);
    setField("eligibility", "degree_requirements", parseListString(reviewForm.degree_requirements));
    setField("eligibility", "eligible_branches", parseListString(reviewForm.eligible_branches));
    setField("eligibility", "excluded_branches", parseListString(reviewForm.excluded_branches));
    setField("eligibility", "cgpa_cutoff", parseOptionalNum(reviewForm.cgpa_cutoff));
    setField("eligibility", "min_percentage_cutoff", parseOptionalNum(reviewForm.min_percentage_cutoff));
    setField("eligibility", "min_class_10_percentage", parseOptionalNum(reviewForm.min_class_10_percentage));
    setField("eligibility", "min_class_12_percentage", parseOptionalNum(reviewForm.min_class_12_percentage));
    const parsedYears = (parseListString(reviewForm.graduation_year) || [])
      .map((y) => Number(y))
      .filter((y) => Number.isInteger(y) && y >= 2020 && y <= 2035);
    setField("eligibility", "graduation_year", parsedYears.length ? parsedYears : null);
    setField("eligibility", "max_active_backlogs", parseOptionalNum(reviewForm.max_active_backlogs));
    setField("eligibility", "max_historical_backlogs", parseOptionalNum(reviewForm.max_historical_backlogs));
    setField("eligibility", "max_education_gap_years", parseOptionalNum(reviewForm.max_education_gap_years));

    const compResult = resolveReviewCompensation(reviewForm);
    if (compResult.error) {
      setError(compResult.error);
      setSavingReview(false);
      return;
    }
    setField("compensation", "monthly_stipend_inr", compResult.monthly_stipend_inr);
    setField("compensation", "annual_ctc_lpa", compResult.annual_ctc_lpa);
    setField("compensation", "annual_ctc_min_lpa", compResult.annual_ctc_min_lpa);
    setField("compensation", "annual_ctc_max_lpa", compResult.annual_ctc_max_lpa);
    setField("compensation", "base_salary_lpa", compResult.base_salary_lpa);
    setField("compensation", "package_summary", compResult.package_summary);
    setField("recruitment", "application_deadline", reviewForm.application_deadline.trim() || null);
    setField("recruitment", "registration_link", reviewForm.registration_link.trim() || null);
    const parsedRounds = parseListString(reviewForm.selection_rounds);
    setField("recruitment", "selection_rounds", parsedRounds);
    setField("recruitment", "round_count", parsedRounds ? parsedRounds.length : null);
    setField("recruitment", "required_documents", parseListString(reviewForm.required_documents));

    try {
      const res = await reviewNotice(selectedNotice.notice_id, {
        title: reviewForm.title.trim() || selectedNotice.title,
        company_name: reviewForm.company_name.trim() || null,
        role_title: reviewForm.role_title.trim() || null,
        opportunity_type: reviewForm.opportunity_type || "UNKNOWN",
        deadline_iso: reviewForm.deadline_iso.trim() || null,
        structured_data: sd,
        conflicts: reviewForm.resolve_conflicts ? [] : selectedNotice.conflicts,
        change_summary: approve ? "Human verified & approved notice" : "Updated extracted fields",
        approve,
      });
      setSelectedNotice(res.notice);
      hydrateReviewForm(res.notice);
      await refreshNotices();
      if (!isOfficer) {
        await refreshTasks();
      }
      setBanner(
        approve
          ? isOfficer
            ? `Approved & published notice (v${res.notice.current_version}) to your institution and recalculated student eligibility.`
            : `Approved notice (v${res.notice.current_version}), recalculated eligibility, and generated ${res.tasks_generated} action task(s).`
          : `Saved draft changes as v${res.notice.current_version} (${formatOpportunityType(res.notice.opportunity_type)}).`
      );
      if (approve) setSection(isOfficer ? "details" : "eligibility");
    } catch (err) {
      setError(err.message || "Failed to save review.");
    } finally {
      setSavingReview(false);
    }
  }

  async function handleArchiveNotice() {
    if (!isOfficer || !selectedNotice || selectedNotice.status === "archived") return;
    setArchivingNotice(true);
    setError("");
    setBanner("");
    try {
      await archiveOfficerNotice(selectedNotice.notice_id);
      const detail = await fetchNoticeDetail(selectedNotice.notice_id);
      setSelectedNotice(detail);
      hydrateReviewForm(detail);
      await refreshNotices();
      setBanner("Notice archived and hidden from active student drives.");
    } catch (err) {
      setError(err.message || "Could not archive notice.");
    } finally {
      setArchivingNotice(false);
    }
  }

  async function handleRecalculateEligibility(useOverride = false) {
    if (!selectedNotice || evaluating) return;
    setEvaluating(true);
    setError("");
    try {
      const res = await evaluateNotice(
        selectedNotice.notice_id,
        useOverride && branchOverride.trim()
          ? { override_branch: branchOverride.trim() }
          : {}
      );
      if (useOverride && branchOverride.trim()) {
        setAdHocEval(res);
      } else {
        setAdHocEval(null);
        const detail = await fetchNoticeDetail(selectedNotice.notice_id);
        setSelectedNotice(detail);
        await refreshNotices();
        setBanner("Eligibility recalculated against your current saved profile.");
      }
    } catch (err) {
      setError(err.message || "Eligibility evaluation failed.");
    } finally {
      setEvaluating(false);
    }
  }

  async function handleAddTask(e) {
    e.preventDefault();
    if (!newTaskTitle.trim() || addingTask) return;
    setAddingTask(true);
    setError("");
    try {
      await createActionTask({
        company_name: newTaskCompany.trim() || selectedNotice?.company_name || "General",
        role_title: selectedNotice?.role_title || undefined,
        notice_id: selectedNotice?.notice_id || undefined,
        title: newTaskTitle.trim(),
        due_date: newTaskDue.trim() || undefined,
        priority: newTaskPriority,
      });
      setNewTaskTitle("");
      setNewTaskDue("");
      await refreshTasks();
      setBanner("Task added to your action plan.");
    } catch (err) {
      setError(err.message || "Could not create task.");
    } finally {
      setAddingTask(false);
    }
  }

  async function handleCycleTaskStatus(task) {
    const next =
      task.status === "Pending"
        ? "In Progress"
        : task.status === "In Progress"
        ? "Completed"
        : "Pending";
    try {
      await updateActionTask(task.task_id, { status: next });
      await refreshTasks();
    } catch (err) {
      setError(err.message || "Could not update task.");
    }
  }

  async function handleDeleteTask(taskId) {
    try {
      await deleteActionTask(taskId);
      await refreshTasks();
    } catch (err) {
      setError(err.message || "Could not delete task.");
    }
  }

  async function handleCreateApplication(e) {
    e.preventDefault();
    if (!appForm.company.trim() || !appForm.role.trim()) {
      setError("Company and role are required to track an application.");
      return;
    }
    setError("");
    try {
      await createOrUpdateApplication({
        company: appForm.company.trim(),
        role: appForm.role.trim(),
        status: appForm.status,
        notice_id: selectedNotice?.notice_id || undefined,
        deadline: appForm.deadline.trim() || undefined,
        notes: appForm.notes.trim() || undefined,
      });
      setAppForm({ company: "", role: "", status: "Interested", deadline: "", notes: "" });
      await refreshApplications();
      setBanner("Application saved and status event appended to timeline.");
    } catch (err) {
      setError(err.message || "Could not save application.");
    }
  }

  async function handleAppendEvent(appId) {
    const draft = eventDrafts[appId] || {};
    if (!draft.status) return;
    setError("");
    try {
      await appendApplicationEvent(appId, {
        status: draft.status,
        round_name: draft.round_name?.trim() || undefined,
        round_date: draft.round_date?.trim() || undefined,
        notes: draft.notes?.trim() || undefined,
      });
      setEventDrafts((prev) => ({ ...prev, [appId]: { status: draft.status, round_name: "", round_date: "", notes: "" } }));
      await refreshApplications();
      setBanner("Timeline event recorded.");
    } catch (err) {
      setError(err.message || "Could not record event.");
    }
  }

  const activeEval = adHocEval || selectedNotice?.latest_evaluation;
  const canEditSelectedNotice = Boolean(
    selectedNotice && (isOfficer || selectedNotice.visibility === "private_student")
  );

  return (
    <div className="grid gap-6 lg:grid-cols-[290px_1fr]">
      {/* Left Sidebar: Uploaded Notices */}
      <aside className="space-y-4">
        <div className="rounded-2xl border border-slate-800 bg-[#101a2d] p-4 shadow-xl">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
              Uploaded Notices ({notices.length})
            </h2>
            <button
              type="button"
              onClick={() => setSection("upload")}
              className="rounded-lg bg-indigo-500 px-2.5 py-1 text-xs font-bold text-white hover:bg-indigo-400"
            >
              + Upload
            </button>
          </div>

          <div className="mt-3 max-h-[520px] space-y-2 overflow-y-auto pr-1">
            {notices.length === 0 ? (
              <p className="py-6 text-center text-xs text-slate-500">
                No notices uploaded yet. Upload a PDF or paste an email/WhatsApp notice.
              </p>
            ) : (
              notices.map((n) => {
                const isSelected = selectedNotice?.notice_id === n.notice_id;
                return (
                  <button
                    key={n.notice_id}
                    type="button"
                    onClick={() =>
                      openNotice(
                        n.notice_id,
                        n.status === "approved" || n.status === "archived" ? "details" : "review"
                      )
                    }
                    className={`w-full rounded-xl border p-3 text-left transition ${
                      isSelected
                        ? "border-indigo-500 bg-indigo-500/15"
                        : "border-slate-800 bg-[#0a1221] hover:border-slate-700"
                    }`}
                  >
                    <p className="truncate text-xs font-bold text-white">{n.title}</p>
                    <p className="mt-0.5 text-[11px] text-slate-400">
                      v{n.current_version} ·{" "}
                      {n.status === "approved"
                        ? "Approved"
                        : n.status === "archived"
                        ? "Archived"
                        : "Pending review"}
                      {n.deadline_iso ? ` · Due ${n.deadline_iso}` : ""}
                    </p>
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {n.opportunity_type && (
                        <span className="rounded-full border border-indigo-400/30 bg-indigo-500/10 px-2 py-0.5 text-[10px] font-semibold text-indigo-300">
                          {formatOpportunityType(n.opportunity_type)}
                        </span>
                      )}
                      {n.latest_evaluation?.verdict && (
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${getVerdictStyle(
                            n.latest_evaluation.verdict
                          )}`}
                        >
                          {n.latest_evaluation.verdict.replace(/_/g, " ")}
                        </span>
                      )}
                      {n.conflicts_count > 0 && (
                        <span className="rounded-full border border-red-500/30 bg-red-500/10 px-2 py-0.5 text-[10px] font-semibold text-red-300">
                          {n.conflicts_count} conflict{n.conflicts_count > 1 ? "s" : ""}
                        </span>
                      )}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>
      </aside>

      {/* Main Content Area */}
      <section className="space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-[#101a2d] p-3">
          <div className="flex flex-wrap gap-1.5">
            {[
              ["upload", "A. Upload Notice"],
              ["review", "B. Review & Edit"],
              ["details", "C. Notice Details"],
              ["eligibility", "D. Eligibility"],
              ["tasks", `E. Action Plan (${tasks.filter((t) => t.status !== "Completed").length})`],
              ["timeline", `F. Applications (${applications.length})`],
            ].map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setSection(key)}
                className={`rounded-lg px-3 py-1.5 text-xs font-bold transition ${
                  section === key
                    ? "bg-indigo-500 text-white shadow"
                    : "text-slate-400 hover:bg-[#0a1221] hover:text-white"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {banner && (
          <div role="status" className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs font-medium text-emerald-300">
            ✓ {banner}
          </div>
        )}
        {error && (
          <div role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-300">
            {error}
          </div>
        )}
        {loadingNotice && (
          <div className="rounded-xl border border-indigo-500/20 bg-[#101a2d] p-6 text-center text-xs text-indigo-200">
            Loading notice details...
          </div>
        )}

        {/* A. UPLOAD NOTICE */}
        {section === "upload" && (
          <div className="rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-6">
            <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
              Notice Intelligence Ingestion
            </p>
            <h3 className="mt-1 text-xl font-bold text-white">
              Upload PDF or Paste Placement Announcement
            </h3>
            <p className="mt-1 text-xs text-slate-400">
              Supports multi-page PDFs, job descriptions, placement emails, and WhatsApp announcements.
              Extracted fields always preserve page citations and require your review before confirmation.
            </p>

            <div className="mt-4 flex gap-2">
              <button
                type="button"
                onClick={() => setUploadMode("pdf")}
                className={`rounded-lg border px-3.5 py-1.5 text-xs font-semibold ${
                  uploadMode === "pdf"
                    ? "border-indigo-500 bg-indigo-500/15 text-white"
                    : "border-slate-700 bg-[#0a1221] text-slate-400"
                }`}
              >
                PDF / TXT Upload
              </button>
              <button
                type="button"
                onClick={() => setUploadMode("text")}
                className={`rounded-lg border px-3.5 py-1.5 text-xs font-semibold ${
                  uploadMode === "text"
                    ? "border-indigo-500 bg-indigo-500/15 text-white"
                    : "border-slate-700 bg-[#0a1221] text-slate-400"
                }`}
              >
                Paste Email / WhatsApp / JD Text
              </button>
            </div>

            <form onSubmit={handleUploadSubmit} className="mt-4 space-y-4">
              <div>
                <label className="mb-1 block text-xs font-semibold text-slate-300">
                  Optional Notice Title
                </label>
                <input
                  type="text"
                  value={noticeTitle}
                  onChange={(e) => setNoticeTitle(e.target.value)}
                  placeholder="e.g., Google SWE Intern 2027 Campus Drive"
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-xs text-white outline-none focus:border-indigo-500"
                />
              </div>

              {uploadMode === "pdf" ? (
                <div className="rounded-xl border border-dashed border-slate-700 bg-[#0a1221] p-6 text-center">
                  <input
                    id="notice-file-input"
                    type="file"
                    accept=".pdf,.txt,application/pdf,text/plain"
                    onChange={(e) => setPdfFile(e.target.files?.[0] || null)}
                    className="mx-auto block text-xs text-slate-300 file:mr-3 file:rounded-lg file:border-0 file:bg-indigo-500 file:px-3 file:py-1.5 file:text-xs file:font-bold file:text-white hover:file:bg-indigo-400"
                  />
                  <p className="mt-2 text-[11px] text-slate-500">
                    Allowed: .pdf or .txt · Max 10 MB · Duplicate files automatically detected via SHA-256.
                  </p>
                  {pdfFile && (
                    <p className="mt-2 text-xs font-medium text-indigo-300">
                      Selected: {pdfFile.name} ({Math.round(pdfFile.size / 1024)} KB)
                    </p>
                  )}
                </div>
              ) : (
                <>
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-slate-300">
                      Source Type
                    </label>
                    <select
                      value={sourceType}
                      onChange={(e) => setSourceType(e.target.value)}
                      className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-2 text-xs text-slate-200 outline-none focus:border-indigo-500"
                    >
                      <option value="pasted_text">Placement Announcement</option>
                      <option value="email">Placement Email</option>
                      <option value="whatsapp">WhatsApp Message</option>
                      <option value="job_description">Job Description</option>
                    </select>
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-slate-300">
                      Notice Content
                    </label>
                    <textarea
                      rows={9}
                      value={pastedText}
                      onChange={(e) => setPastedText(e.target.value)}
                      placeholder="Paste full placement notice, email, or WhatsApp announcement here..."
                      className="w-full rounded-xl border border-slate-700 bg-[#0a1221] p-3.5 text-xs leading-5 text-white outline-none placeholder:text-slate-600 focus:border-indigo-500"
                    />
                  </div>
                </>
              )}

              <button
                type="submit"
                disabled={uploading}
                className="rounded-xl bg-indigo-500 px-5 py-2.5 text-xs font-bold text-white shadow-lg shadow-indigo-500/20 hover:bg-indigo-400 disabled:opacity-50"
              >
                {uploading ? "Extracting notice & evaluating eligibility..." : "Extract & Review Notice →"}
              </button>
            </form>
          </div>
        )}

        {/* B. EXTRACTED NOTICE REVIEW */}
        {section === "review" && (
          <div className="rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-6">
            {!selectedNotice || !reviewForm ? (
              <p className="py-8 text-center text-xs text-slate-400">
                Select a notice from the sidebar or upload one first to review extracted fields.
              </p>
            ) : (
              <div className="space-y-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
                      Human Verification · Version {selectedNotice.current_version}
                    </p>
                    <h3 className="mt-1 text-lg font-bold text-white">{selectedNotice.title}</h3>
                  </div>
                  <div className="flex flex-wrap gap-2 text-[11px]">
                    <span className="rounded-full border border-slate-700 bg-[#0a1221] px-2.5 py-0.5 text-slate-300">
                      Missing: {selectedNotice.missing_fields_count}
                    </span>
                    <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-0.5 text-amber-300">
                      Ambiguous: {selectedNotice.ambiguous_fields_count}
                    </span>
                    <span className="rounded-full border border-red-500/30 bg-red-500/10 px-2.5 py-0.5 text-red-300">
                      Conflicts: {selectedNotice.conflicts_count}
                    </span>
                  </div>
                </div>

                {/* Scanned image-only PDF warning (warning-only; no cloud OCR) */}
                {selectedNotice.document?.is_scanned && !selectedNotice.document?.ocr_used && (
                  <div
                    role="alert"
                    className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-100"
                  >
                    <p className="font-bold uppercase tracking-wider text-amber-300">
                      Scanned Image-Only PDF Detected
                    </p>
                    <p className="mt-1 leading-relaxed text-amber-100/90">
                      This PDF appears to be a scanned image without selectable text, and automated OCR is unavailable on this server. No fields have been guessed. Please switch to{" "}
                      <strong>Paste Email / WhatsApp / JD Text</strong> in the Upload tab to paste extracted text, or upload a text-readable PDF.
                    </p>
                  </div>
                )}

                {/* Conflicts callout */}
                {Array.isArray(selectedNotice.conflicts) && selectedNotice.conflicts.length > 0 && (
                  <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-xs">
                    <p className="font-bold uppercase tracking-wider text-red-300">
                      Conflicting Information Detected
                    </p>
                    <div className="mt-2 space-y-2 text-red-200">
                      {selectedNotice.conflicts.map((c, idx) => (
                        <div key={idx} className="rounded-lg border border-red-500/20 bg-[#0a1221]/80 p-2.5">
                          <p className="font-semibold">{c.label}: {c.reason}</p>
                          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-slate-300">
                            {(c.sources || []).map((s, sIdx) => (
                              <li key={sIdx}>
                                Value <strong>{String(s.value)}</strong> (Page {s.page || "?"}
                                {s.notice_title ? ` · ${s.notice_title}` : ""})
                              </li>
                            ))}
                          </ul>
                        </div>
                      ))}
                    </div>
                    <label className="mt-3 flex cursor-pointer items-center gap-2 text-xs text-red-200">
                      <input
                        type="checkbox"
                        checked={reviewForm.resolve_conflicts}
                        onChange={(e) => setReviewForm((f) => ({ ...f, resolve_conflicts: e.target.checked }))}
                        className="accent-indigo-500"
                      />
                      Mark conflicts resolved with my edited values below
                    </label>
                  </div>
                )}

                {/* Editable structured fields */}
                <div className="grid gap-4 sm:grid-cols-2">
                  {/* Opportunity Classification Selector (persisted via PUT /api/notices/{id}/review) */}
                  {(() => {
                    const otMeta = fmeta(selectedNotice.structured_data, "opportunity", "opportunity_type");
                    return (
                      <div className="rounded-xl border border-indigo-500/30 bg-[#0a1221] p-3">
                        <div className="mb-1.5 flex items-center justify-between gap-2">
                          <label
                            htmlFor="notice-opportunity-type"
                            className="text-[11px] font-semibold text-indigo-200"
                          >
                            Opportunity Classification
                          </label>
                          <span
                            className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${getFieldStatusBadge(
                              otMeta.status
                            )}`}
                          >
                            {otMeta.status}
                            {otMeta.page ? ` · p.${otMeta.page}` : ""}
                          </span>
                        </div>
                        <select
                          id="notice-opportunity-type"
                          aria-label="Opportunity Classification"
                          disabled={!canEditSelectedNotice}
                          value={reviewForm.opportunity_type || "UNKNOWN"}
                          onChange={(e) =>
                            setReviewForm((f) => ({ ...f, opportunity_type: e.target.value }))
                          }
                          className="w-full rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500 disabled:cursor-not-allowed disabled:opacity-60"
                        >
                          {OPPORTUNITY_TYPE_OPTIONS.map((opt) => (
                            <option key={opt.value} value={opt.value}>
                              {opt.label} ({opt.value})
                            </option>
                          ))}
                        </select>
                        {otMeta.source_text && (
                          <p className="mt-1 line-clamp-2 text-[10px] text-slate-500">
                            Source: “{otMeta.source_text}”
                          </p>
                        )}
                      </div>
                    );
                  })()}

                  {[
                    ["company_name", "Company Name", "company", "company_name"],
                    ["role_title", "Role(s) / Title(s) (comma-separated)", "opportunity", "role_title"],
                    ["employment_type", "Employment Type", "opportunity", "employment_type"],
                    ["work_location", "Work Location", "opportunity", "work_location"],
                    ["work_mode", "Work Mode (Remote/Hybrid/Onsite)", "opportunity", "work_mode"],
                    ["degree_requirements", "Degrees (comma-separated)", "eligibility", "degree_requirements"],
                    ["eligible_branches", "Eligible Branches (comma-separated)", "eligibility", "eligible_branches"],
                    ["excluded_branches", "Excluded Branches (comma-separated)", "eligibility", "excluded_branches"],
                    ["cgpa_cutoff", "Minimum CGPA Cutoff", "eligibility", "cgpa_cutoff"],
                    ["min_percentage_cutoff", "Min Degree / Engineering %", "eligibility", "min_percentage_cutoff"],
                    ["min_class_10_percentage", "Min Class 10 %", "eligibility", "min_class_10_percentage"],
                    ["min_class_12_percentage", "Min Class 12 %", "eligibility", "min_class_12_percentage"],
                    ["graduation_year", "Graduation Year(s) (e.g. 2027)", "eligibility", "graduation_year"],
                    ["max_active_backlogs", "Max Active Backlogs (0 = none)", "eligibility", "max_active_backlogs"],
                    ["max_historical_backlogs", "Max Historical Backlogs", "eligibility", "max_historical_backlogs"],
                    ["max_education_gap_years", "Max Education Gap (Years)", "eligibility", "max_education_gap_years"],
                    ["monthly_stipend_inr", "Monthly Stipend (INR)", "compensation", "monthly_stipend_inr"],
                    ["annual_ctc_lpa", "Annual CTC (LPA)", "compensation", "annual_ctc_lpa"],
                    ["annual_ctc_min_lpa", "Annual CTC Min (LPA, range)", "compensation", "annual_ctc_min_lpa"],
                    ["annual_ctc_max_lpa", "Annual CTC Max (LPA, range)", "compensation", "annual_ctc_max_lpa"],
                    ["base_salary_lpa", "Annual Base Salary (LPA)", "compensation", "base_salary_lpa"],
                    ["application_deadline", "Deadline Text", "recruitment", "application_deadline"],
                    ["deadline_iso", "Confirmed Deadline ISO (YYYY-MM-DD)", "recruitment", "application_deadline"],
                    ["registration_link", "Registration Link", "recruitment", "registration_link"],
                    ["selection_rounds", "Selection Rounds (comma-separated)", "recruitment", "selection_rounds"],
                    ["required_documents", "Required Documents (comma-separated)", "recruitment", "required_documents"],
                  ].map(([fieldKey, label, sec, sdKey]) => {
                    const meta = fmeta(selectedNotice.structured_data, sec, sdKey);
                    return (
                      <div key={fieldKey} className="rounded-xl border border-slate-800 bg-[#0a1221] p-3">
                        <div className="mb-1.5 flex items-center justify-between gap-2">
                          <label className="text-[11px] font-semibold text-slate-300">{label}</label>
                          <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${getFieldStatusBadge(meta.status)}`}>
                            {meta.status}
                            {meta.page ? ` · p.${meta.page}` : ""}
                          </span>
                        </div>
                        <input
                          type="text"
                          disabled={!canEditSelectedNotice}
                          value={reviewForm[fieldKey] ?? ""}
                          onChange={(e) => {
                            const val = e.target.value;
                            if (
                              fieldKey === "annual_ctc_lpa" ||
                              fieldKey === "annual_ctc_min_lpa" ||
                              fieldKey === "annual_ctc_max_lpa"
                            ) {
                              setReviewForm((f) => updateReviewCtcField(f, fieldKey, val));
                            } else {
                              setReviewForm((f) => ({ ...f, [fieldKey]: val }));
                            }
                          }}
                          placeholder="Not specified"
                          className="w-full rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500 disabled:cursor-not-allowed disabled:opacity-60"
                        />
                        {meta.source_text && (
                          <p className="mt-1 line-clamp-2 text-[10px] text-slate-500">
                            Source: “{meta.source_text}”
                          </p>
                        )}
                      </div>
                    );
                  })}
                </div>

                {!canEditSelectedNotice ? (
                  <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 px-4 py-3 text-xs text-indigo-200">
                    This institution notice was published by your Placement Cell and is read-only for students. Switch to <strong>Eligibility Results</strong> or <strong>Action Plan</strong> to evaluate your profile and manage tasks.
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-3 pt-2">
                    <button
                      type="button"
                      disabled={savingReview || archivingNotice}
                      onClick={() => handleSaveReview({ approve: false })}
                      className="rounded-xl border border-slate-700 bg-[#0a1221] px-4 py-2.5 text-xs font-bold text-slate-200 hover:border-indigo-400 hover:text-white disabled:opacity-50"
                    >
                      Save Draft Changes
                    </button>
                    <button
                      type="button"
                      disabled={savingReview || archivingNotice}
                      onClick={() => handleSaveReview({ approve: true })}
                      className="rounded-xl bg-emerald-500 px-5 py-2.5 text-xs font-bold text-slate-950 shadow hover:bg-emerald-400 disabled:opacity-50"
                    >
                      {savingReview
                        ? "Saving..."
                        : isOfficer
                        ? "✓ Approve & Publish to Institution"
                        : "✓ Approve, Evaluate & Generate Action Plan"}
                    </button>
                    {isOfficer && selectedNotice.status !== "archived" && (
                      <button
                        type="button"
                        disabled={savingReview || archivingNotice}
                        onClick={handleArchiveNotice}
                        className="rounded-xl border border-red-500/40 bg-red-500/10 px-4 py-2.5 text-xs font-bold text-red-300 hover:bg-red-500/20 disabled:opacity-50"
                      >
                        {archivingNotice ? "Archiving..." : "Archive Notice"}
                      </button>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* C. NOTICE DETAILS */}
        {section === "details" && (
          <div className="rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-6">
            {!selectedNotice ? (
              <p className="py-8 text-center text-xs text-slate-400">
                Select a notice from the sidebar to view its approved details and version history.
              </p>
            ) : (
              <div className="space-y-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
                      Notice v{selectedNotice.current_version} · {selectedNotice.status} ·{" "}
                      {formatOpportunityType(selectedNotice.opportunity_type)}
                    </p>
                    <h3 className="mt-1 text-xl font-bold text-white">
                      {selectedNotice.company_name || "Company not listed"} — {selectedNotice.role_title || selectedNotice.title}
                    </h3>
                    <p className="mt-1 text-xs text-slate-400">
                      Source: {selectedNotice.document?.original_filename || "Pasted notice"} ·{" "}
                      {selectedNotice.document?.page_count || 1} page(s)
                      {selectedNotice.document?.is_scanned ? " · Scanned PDF" : ""}
                      {selectedNotice.document?.ocr_used ? " · OCR used" : ""}
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {canEditSelectedNotice && (
                      <button
                        type="button"
                        onClick={() => setSection("review")}
                        className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-indigo-400"
                      >
                        Edit Notice
                      </button>
                    )}
                    {isOfficer && selectedNotice.status !== "archived" && (
                      <button
                        type="button"
                        disabled={archivingNotice}
                        onClick={handleArchiveNotice}
                        className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-1.5 text-xs font-semibold text-red-300 hover:bg-red-500/20 disabled:opacity-50"
                      >
                        {archivingNotice ? "Archiving..." : "Archive Notice"}
                      </button>
                    )}
                    {!isOfficer && (
                      <button
                        type="button"
                        onClick={() => {
                          setAppForm({
                            company: selectedNotice.company_name || "",
                            role: selectedNotice.role_title || "",
                            status: "Interested",
                            deadline: selectedNotice.deadline_iso || "",
                            notes: `Linked to notice: ${selectedNotice.title}`,
                          });
                          setSection("timeline");
                        }}
                        className="rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-400"
                      >
                        Track Application →
                      </button>
                    )}
                  </div>
                </div>

                <div className="grid gap-3 sm:grid-cols-3">
                  <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-3.5 text-xs">
                    <p className="text-slate-500">Package / Compensation</p>
                    <p className="mt-1 font-bold text-white">
                      {fval(selectedNotice.structured_data, "compensation", "package_summary") || "Not disclosed"}
                    </p>
                  </div>
                  <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-3.5 text-xs">
                    <p className="text-slate-500">Application Deadline</p>
                    <p className="mt-1 font-bold text-white">
                      {selectedNotice.deadline_iso || fval(selectedNotice.structured_data, "recruitment", "application_deadline") || "Not specified"}
                    </p>
                  </div>
                  <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-3.5 text-xs">
                    <p className="text-slate-500">Location & Mode</p>
                    <p className="mt-1 font-bold text-white">
                      {fval(selectedNotice.structured_data, "opportunity", "work_location") || "Not specified"}
                      {fval(selectedNotice.structured_data, "opportunity", "work_mode")
                        ? ` (${fval(selectedNotice.structured_data, "opportunity", "work_mode")})`
                        : ""}
                    </p>
                  </div>
                </div>

                <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4 text-xs">
                  <p className="font-bold uppercase tracking-wider text-indigo-400">Selection Rounds & Documents</p>
                  <p className="mt-2 text-slate-300">
                    <strong>Rounds:</strong>{" "}
                    {toListString(fval(selectedNotice.structured_data, "recruitment", "selection_rounds")) || "Not specified"}
                  </p>
                  <p className="mt-1 text-slate-300">
                    <strong>Documents:</strong>{" "}
                    {toListString(fval(selectedNotice.structured_data, "recruitment", "required_documents")) || "Not specified"}
                  </p>
                  {fval(selectedNotice.structured_data, "recruitment", "registration_link") && (
                    <a
                      href={fval(selectedNotice.structured_data, "recruitment", "registration_link")}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="mt-2 inline-block font-semibold text-indigo-300 hover:underline"
                    >
                      Open Registration Link ↗
                    </a>
                  )}
                </div>

                {Array.isArray(selectedNotice.versions) && selectedNotice.versions.length > 0 && (
                  <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                    <p className="text-xs font-bold uppercase tracking-wider text-slate-400">Version History</p>
                    <div className="mt-2 space-y-1.5 text-xs">
                      {selectedNotice.versions.map((v) => (
                        <div key={v.version_number} className="flex flex-wrap items-center justify-between gap-2 text-slate-300">
                          <span>
                            <strong>v{v.version_number}</strong> — {v.change_summary}
                            {v.approved ? " (Approved)" : ""}
                          </span>
                          <span className="text-[11px] text-slate-500">{formatDate(v.created_at)}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* D. ELIGIBILITY RESULTS */}
        {section === "eligibility" && (
          <div className="rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-6">
            {!selectedNotice ? (
              <p className="py-8 text-center text-xs text-slate-400">
                Select or upload a notice to inspect its criterion-by-criterion eligibility evaluation.
              </p>
            ) : (
              <div className="space-y-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
                      Evidence-Based Eligibility · Notice v{activeEval?.notice_version || selectedNotice.current_version}
                    </p>
                    <h3 className="mt-1 text-lg font-bold text-white">{selectedNotice.title}</h3>
                  </div>
                  {activeEval?.verdict && (
                    <span className={`rounded-full border px-3 py-1 text-xs font-bold uppercase ${getVerdictStyle(activeEval.verdict)}`}>
                      {activeEval.verdict.replace(/_/g, " ")}
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={evaluating}
                    onClick={() => handleRecalculateEligibility(false)}
                    className="rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-400 disabled:opacity-50"
                  >
                    {evaluating ? "Evaluating..." : "↻ Recalculate Against My Profile"}
                  </button>
                  <input
                    type="text"
                    aria-label="Test another branch"
                    value={branchOverride}
                    onChange={(e) => setBranchOverride(e.target.value)}
                    placeholder="Test another branch (e.g. ECE, Mechanical)..."
                    className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
                  />
                  <button
                    type="button"
                    disabled={!branchOverride.trim() || evaluating}
                    onClick={() => handleRecalculateEligibility(true)}
                    className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-indigo-400 disabled:opacity-40"
                  >
                    {evaluating ? "Checking..." : "Check Branch (Profile Unchanged)"}
                  </button>
                </div>

                {activeEval && (
                  <>
                    <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4 text-xs leading-6 text-slate-200">
                      <strong>Explanation:</strong> {activeEval.explanation}
                    </div>

                    <div className="overflow-x-auto rounded-xl border border-slate-800 bg-[#0a1221]">
                      <table className="w-full text-left text-xs">
                        <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-500">
                          <tr>
                            <th className="px-4 py-2.5">Criterion</th>
                            <th className="px-4 py-2.5">Notice Requirement</th>
                            <th className="px-4 py-2.5">Student Profile</th>
                            <th className="px-4 py-2.5">Result</th>
                            <th className="px-4 py-2.5">Citation</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-800/70 text-slate-300">
                          {(activeEval.checked_criteria || []).map((row, idx) => (
                            <tr key={idx}>
                              <td className="px-4 py-2.5 font-semibold text-white">{row.criterion}</td>
                              <td className="px-4 py-2.5">{row.requirement}</td>
                              <td className="px-4 py-2.5">{row.student_value}</td>
                              <td className="px-4 py-2.5">
                                <span
                                  className={`rounded-full border px-2 py-0.5 text-[10px] font-bold uppercase ${
                                    row.result === "Passed"
                                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                                      : row.result === "Failed"
                                      ? "border-red-500/30 bg-red-500/10 text-red-300"
                                      : "border-amber-500/30 bg-amber-500/10 text-amber-300"
                                  }`}
                                >
                                  {row.result}
                                </span>
                              </td>
                              <td className="px-4 py-2.5 text-[11px] text-slate-400">
                                {row.source_page ? `Page ${row.source_page}` : "—"}
                                {row.source_text ? ` · "${row.source_text.slice(0, 70)}..."` : ""}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>

                    {Array.isArray(activeEval.missing_criteria) && activeEval.missing_criteria.length > 0 && (
                      <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 p-3.5 text-xs text-amber-200">
                        <p className="font-bold uppercase tracking-wider text-amber-300">Missing / Unverified Criteria</p>
                        <ul className="mt-1 list-disc space-y-0.5 pl-4">
                          {activeEval.missing_criteria.map((m, i) => (
                            <li key={i}>{m}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </>
                )}
              </div>
            )}
          </div>
        )}

        {/* E. ACTION PLAN */}
        {section === "tasks" && (
          <div className="space-y-4 rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
                  Personalized Action Plan
                </p>
                <h3 className="mt-1 text-lg font-bold text-white">Deadlines & Preparation Tasks</h3>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {selectedNotice && (
                  <button
                    type="button"
                    onClick={async () => {
                      const res = await generateNoticeActionPlan(selectedNotice.notice_id);
                      await refreshTasks();
                      setBanner(`Generated ${res.created_count} new task(s) for ${selectedNotice.company_name || selectedNotice.title}.`);
                    }}
                    className="rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-400"
                  >
                    + Generate Tasks for Selected Notice
                  </button>
                )}
                <input
                  type="text"
                  value={taskCompanyFilter}
                  onChange={(e) => setTaskCompanyFilter(e.target.value)}
                  placeholder="Filter by company..."
                  className="rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
                />
                <label className="flex cursor-pointer items-center gap-1.5 text-xs text-slate-300">
                  <input
                    type="checkbox"
                    checked={taskOverdueOnly}
                    onChange={(e) => setTaskOverdueOnly(e.target.checked)}
                    className="accent-red-500"
                  />
                  Overdue only
                </label>
              </div>
            </div>

            <form onSubmit={handleAddTask} className="grid gap-2 rounded-xl border border-slate-800 bg-[#0a1221] p-3 sm:grid-cols-5">
              <input
                type="text"
                value={newTaskTitle}
                onChange={(e) => setNewTaskTitle(e.target.value)}
                placeholder="New task title..."
                className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500 sm:col-span-2"
              />
              <input
                type="text"
                value={newTaskCompany}
                onChange={(e) => setNewTaskCompany(e.target.value)}
                placeholder="Company"
                className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
              />
              <input
                type="date"
                value={newTaskDue}
                onChange={(e) => setNewTaskDue(e.target.value)}
                className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
              />
              <div className="flex gap-1.5">
                <select
                  value={newTaskPriority}
                  onChange={(e) => setNewTaskPriority(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-[#101a2d] px-2 py-1.5 text-xs text-slate-200"
                >
                  <option value="high">High</option>
                  <option value="medium">Medium</option>
                  <option value="low">Low</option>
                </select>
                <button
                  type="submit"
                  disabled={addingTask || !newTaskTitle.trim()}
                  className="flex-1 rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-400 disabled:opacity-50"
                >
                  {addingTask ? "Adding..." : "Add"}
                </button>
              </div>
            </form>

            {tasks.length === 0 ? (
              <p className="py-8 text-center text-xs text-slate-500">
                No tasks yet. Approve a notice or add a task above.
              </p>
            ) : (
              <div className="space-y-2.5">
                {tasks.map((t) => (
                  <div
                    key={t.task_id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0a1221] p-3.5"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <p className={`text-xs font-bold ${t.status === "Completed" ? "text-slate-500 line-through" : "text-white"}`}>
                          {t.title}
                        </p>
                        <span className="rounded border border-slate-700 bg-[#101a2d] px-2 py-0.5 text-[10px] text-indigo-300">
                          {t.company_name}
                        </span>
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${
                            t.priority === "high"
                              ? "border-red-500/30 bg-red-500/10 text-red-300"
                              : t.priority === "low"
                              ? "border-slate-700 bg-slate-800 text-slate-400"
                              : "border-amber-500/30 bg-amber-500/10 text-amber-300"
                          }`}
                        >
                          {t.priority}
                        </span>
                        {t.is_overdue && (
                          <span className="rounded-full border border-red-500/40 bg-red-500/20 px-2 py-0.5 text-[10px] font-bold text-red-200">
                            Overdue
                          </span>
                        )}
                      </div>
                      {t.description && <p className="mt-1 text-[11px] text-slate-400">{t.description}</p>}
                      <p className="mt-1 text-[10px] text-slate-500">
                        {t.due_date ? `Due: ${t.due_date}` : "No confirmed due date"}
                        {t.completed_at ? ` · Completed ${formatDate(t.completed_at)}` : ""}
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => handleCycleTaskStatus(t)}
                        className={`rounded-lg border px-2.5 py-1 text-[11px] font-semibold ${
                          t.status === "Completed"
                            ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                            : t.status === "In Progress"
                            ? "border-sky-500/30 bg-sky-500/10 text-sky-300"
                            : "border-slate-700 bg-[#101a2d] text-slate-300"
                        }`}
                      >
                        {t.status}
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDeleteTask(t.task_id)}
                        className="rounded-lg border border-slate-700 px-2 py-1 text-[11px] text-slate-400 hover:border-red-400 hover:text-red-300"
                      >
                        ✕
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* F. APPLICATION TIMELINE */}
        {section === "timeline" && (
          <div className="space-y-5 rounded-2xl border border-slate-800 bg-[#101a2d] p-5 shadow-xl sm:p-6">
            <div>
              <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
                Application Memory & Stage History
              </p>
              <h3 className="mt-1 text-lg font-bold text-white">Tracked Applications & Timelines</h3>
            </div>

            <form onSubmit={handleCreateApplication} className="grid gap-2.5 rounded-xl border border-slate-800 bg-[#0a1221] p-4 sm:grid-cols-5">
              <input
                type="text"
                value={appForm.company}
                onChange={(e) => setAppForm((f) => ({ ...f, company: e.target.value }))}
                placeholder="Company"
                className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
              />
              <input
                type="text"
                value={appForm.role}
                onChange={(e) => setAppForm((f) => ({ ...f, role: e.target.value }))}
                placeholder="Role"
                className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
              />
              <select
                value={appForm.status}
                onChange={(e) => setAppForm((f) => ({ ...f, status: e.target.value }))}
                className="rounded-lg border border-slate-700 bg-[#101a2d] px-2 py-1.5 text-xs text-slate-200"
              >
                {APPLICATION_STAGES.map((st) => (
                  <option key={st} value={st}>{st}</option>
                ))}
              </select>
              <input
                type="text"
                value={appForm.notes}
                onChange={(e) => setAppForm((f) => ({ ...f, notes: e.target.value }))}
                placeholder="Notes..."
                className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none focus:border-indigo-500"
              />
              <button
                type="submit"
                className="rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-400"
              >
                + Track / Update
              </button>
            </form>

            {applications.length === 0 ? (
              <p className="py-6 text-center text-xs text-slate-500">
                No tracked applications yet. Add one above or link from a notice.
              </p>
            ) : (
              <div className="space-y-4">
                {applications.map((appItem) => {
                  const draft = eventDrafts[appItem.id] || {
                    status: appItem.status,
                    round_name: "",
                    round_date: "",
                    notes: "",
                  };
                  return (
                    <div key={appItem.id} className="rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <h4 className="text-sm font-bold text-white">
                            {appItem.company} — {appItem.role}
                          </h4>
                          <p className="text-[11px] text-slate-400">
                            Updated: {formatDate(appItem.updated_at)}
                            {appItem.deadline ? ` · Deadline: ${appItem.deadline}` : ""}
                          </p>
                        </div>
                        <span className="rounded-full border border-indigo-400/30 bg-indigo-500/15 px-3 py-0.5 text-xs font-bold text-indigo-200">
                          {appItem.status}
                        </span>
                      </div>

                      {/* Chronological event timeline */}
                      {Array.isArray(appItem.events) && appItem.events.length > 0 && (
                        <ol className="mt-3 space-y-1.5 border-l-2 border-indigo-500/30 pl-3 text-xs">
                          {appItem.events.map((ev) => (
                            <li key={ev.id} className="text-slate-300">
                              <span className="font-semibold text-white">{ev.status}</span>
                              {ev.round_name ? ` · ${ev.round_name}` : ""}
                              {ev.round_date ? ` (${ev.round_date})` : ""}
                              {ev.notes ? ` — ${ev.notes}` : ""}
                              <span className="ml-2 text-[10px] text-slate-500">{formatDate(ev.created_at)}</span>
                            </li>
                          ))}
                        </ol>
                      )}

                      {/* Append new status event */}
                      <div className="mt-3 grid gap-2 border-t border-slate-800/80 pt-3 sm:grid-cols-4">
                        <select
                          value={draft.status}
                          onChange={(e) =>
                            setEventDrafts((p) => ({ ...p, [appItem.id]: { ...draft, status: e.target.value } }))
                          }
                          className="rounded-lg border border-slate-700 bg-[#101a2d] px-2 py-1.5 text-xs text-slate-200"
                        >
                          {APPLICATION_STAGES.map((st) => (
                            <option key={st} value={st}>{st}</option>
                          ))}
                        </select>
                        <input
                          type="text"
                          value={draft.round_name}
                          onChange={(e) =>
                            setEventDrafts((p) => ({ ...p, [appItem.id]: { ...draft, round_name: e.target.value } }))
                          }
                          placeholder="Round (e.g. Tech Round 1)"
                          className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none"
                        />
                        <input
                          type="text"
                          value={draft.notes}
                          onChange={(e) =>
                            setEventDrafts((p) => ({ ...p, [appItem.id]: { ...draft, notes: e.target.value } }))
                          }
                          placeholder="Update notes..."
                          className="rounded-lg border border-slate-700 bg-[#101a2d] px-2.5 py-1.5 text-xs text-white outline-none"
                        />
                        <button
                          type="button"
                          onClick={() => handleAppendEvent(appItem.id)}
                          className="rounded-lg bg-indigo-500/20 px-3 py-1.5 text-xs font-bold text-indigo-300 hover:bg-indigo-500/30 hover:text-white"
                        >
                          + Log Stage Event
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
