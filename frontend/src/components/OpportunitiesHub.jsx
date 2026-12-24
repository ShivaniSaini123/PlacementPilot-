import { useCallback, useEffect, useRef, useState } from "react";
import {
  appendApplicationEvent,
  createOrUpdateApplication,
  createSavedOpportunity,
  deleteSavedOpportunity,
  fetchDiscoveredOpportunities,
  fetchJobSearchHistory,
  fetchUnifiedOpportunities,
  isAbortError,
} from "../services/agentApi.js";
import JobCard from "./JobCard.jsx";

const FEED_TABS = [
  ["for_you", "For You"],
  ["all", "All Opportunities"],
  ["on_campus", "On-Campus"],
  ["pool_campus", "Pool-Campus"],
  ["off_campus", "Off-Campus"],
  ["saved", "Saved"],
  ["applied", "Applications"],
  ["history", "Search History"],
];

const APPLICATION_STAGES = [
  "Interested",
  "Applied",
  "Assessment Scheduled",
  "Shortlisted",
  "Interview Scheduled",
  "Offered",
  "Accepted",
  "Rejected",
  "Withdrawn",
];

function formatDate(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleDateString();
}

function getSourceTypeBadge(opportunityType) {
  switch (opportunityType) {
    case "ON_CAMPUS":
      return {
        label: "ON-CAMPUS",
        cls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-200",
      };
    case "POOL_CAMPUS":
      return {
        label: "POOL-CAMPUS",
        cls: "border-violet-500/40 bg-violet-500/15 text-violet-200",
      };
    case "OFF_CAMPUS":
      return {
        label: "OFF-CAMPUS",
        cls: "border-sky-500/40 bg-sky-500/15 text-sky-200",
      };
    default:
      return {
        label: "UNKNOWN · Review Needed",
        cls: "border-amber-500/40 bg-amber-500/15 text-amber-200",
      };
  }
}

function getEligibilityBadge(verdict) {
  switch (verdict) {
    case "eligible":
      return {
        label: "ELIGIBLE",
        cls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
      };
    case "conditionally_eligible":
      return {
        label: "CONDITIONALLY ELIGIBLE",
        cls: "border-sky-500/40 bg-sky-500/15 text-sky-300",
      };
    case "needs_clarification":
      return {
        label: "NEEDS CLARIFICATION",
        cls: "border-amber-500/40 bg-amber-500/15 text-amber-200",
      };
    case "not_eligible":
      return {
        label: "NOT ELIGIBLE",
        cls: "border-red-500/40 bg-red-500/15 text-red-300",
      };
    default:
      return {
        label: "UNKNOWN",
        cls: "border-slate-700 bg-slate-800/80 text-slate-300",
      };
  }
}

function UnifiedOpportunityCard({
  item,
  compareSelected,
  onToggleCompare,
  onToggleSave,
  onTrackStatus,
  busyKey,
}) {
  const [showAllCriteria, setShowAllCriteria] = useState(false);

  const srcBadge = getSourceTypeBadge(item.opportunity_type);
  const verdict = item.eligibility?.verdict || "unknown";
  const eligBadge = getEligibilityBadge(verdict);
  const reasons = Array.isArray(item.eligibility?.reasons)
    ? item.eligibility.reasons
    : [];
  const checkedCriteria = Array.isArray(item.eligibility?.checked_criteria)
    ? item.eligibility.checked_criteria
    : [];
  const isBusy = busyKey === item.opportunity_key;

  return (
    <article
      className={`flex flex-col justify-between rounded-2xl border bg-[#0a1221] p-4 transition ${
        verdict === "not_eligible"
          ? "border-red-500/25 hover:border-red-500/45"
          : verdict === "eligible"
          ? "border-emerald-500/25 hover:border-emerald-400/50"
          : "border-slate-800 hover:border-indigo-500/45"
      }`}
    >
      <div>
        {/* Header: Compare + Title + Badges */}
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <input
                type="checkbox"
                aria-label={`Select ${item.title} at ${item.company} for comparison`}
                checked={compareSelected}
                onChange={() => onToggleCompare(item)}
                className="h-3.5 w-3.5 cursor-pointer rounded border-slate-600 accent-indigo-500"
              />
              <h3 className="truncate text-sm font-bold text-white" title={item.title}>
                {item.title}
              </h3>
            </div>
            <p className="mt-0.5 text-xs font-semibold text-indigo-300">
              {item.company}
            </p>
          </div>

          <span
            className={`shrink-0 rounded-full border px-2.5 py-0.5 text-[10px] font-extrabold tracking-wide ${srcBadge.cls}`}
          >
            {srcBadge.label}
          </span>
        </div>

        {/* Eligibility verdict pill + Application stage */}
        <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
          <span
            className={`rounded-full border px-2.5 py-0.5 text-[10px] font-extrabold tracking-wide ${eligBadge.cls}`}
          >
            {eligBadge.label}
          </span>
          {item.application_status && (
            <span className="rounded-full border border-indigo-400/40 bg-indigo-500/15 px-2.5 py-0.5 text-[10px] font-bold text-indigo-200">
              Status: {item.application_status}
            </span>
          )}
          {item.is_saved && (
            <span className="rounded-full border border-fuchsia-400/35 bg-fuchsia-500/10 px-2 py-0.5 text-[10px] font-semibold text-fuchsia-200">
              Saved
            </span>
          )}
          {item.is_expired && (
            <span className="rounded-full border border-red-500/40 bg-red-500/15 px-2 py-0.5 text-[10px] font-bold text-red-300">
              Expired / Closed
            </span>
          )}
        </div>

        {/* Location, Work Mode, Role Type, Compensation */}
        <div className="mt-2.5 flex flex-wrap gap-1.5 text-[11px]">
          <span className="rounded-md border border-slate-800 bg-[#101a2d] px-2 py-0.5 text-slate-300">
            {item.location || "Location not specified"}
          </span>
          {item.work_mode && item.work_mode !== "Not specified" && (
            <span className="rounded-md border border-cyan-500/25 bg-cyan-500/10 px-2 py-0.5 text-cyan-200">
              {item.work_mode}
            </span>
          )}
          <span className="rounded-md border border-indigo-500/20 bg-indigo-500/10 px-2 py-0.5 text-indigo-200">
            {item.role_type || item.employment_type || "Type not specified"}
          </span>
          <span
            className={`rounded-md border px-2 py-0.5 font-medium ${
              item.monthly_stipend_inr
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : item.annual_ctc_lpa || item.base_salary_lpa
                ? "border-sky-500/30 bg-sky-500/10 text-sky-300"
                : "border-slate-800 bg-[#101a2d] text-slate-400"
            }`}
          >
            {item.compensation_display || "Not disclosed"}
          </span>
        </div>

        {/* Structured Eligibility Metadata Grid */}
        <div className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1.5 rounded-xl border border-slate-800/90 bg-[#0d1627] p-2.5 text-[11px]">
          <div className="min-w-0 break-words">
            <span className="text-slate-500">Grad Year: </span>
            <span className="font-medium text-slate-200">
              {item.graduation_year_display || "Not specified"}
            </span>
          </div>
          <div className="min-w-0 break-words">
            <span className="text-slate-500">Min CGPA/CPI: </span>
            <span className="font-medium text-slate-200">
              {item.min_cgpa_display || "Not disclosed"}
            </span>
          </div>
          <div className="col-span-2 min-w-0 break-words">
            <span className="text-slate-500">Branches: </span>
            <span className="font-medium text-slate-200">
              {item.eligible_branches_display || "Unknown / Not verified"}
            </span>
          </div>
          <div className="min-w-0 break-words">
            <span className="text-slate-500">Backlogs: </span>
            <span className="font-medium text-slate-200">
              {item.active_backlogs_display || "Not disclosed"}
            </span>
          </div>
          <div className="min-w-0 break-words">
            <span className="text-slate-500">Deadline: </span>
            <span
              className={`font-medium ${
                item.is_expired
                  ? "text-red-300"
                  : item.deadline_verified
                  ? "text-emerald-300"
                  : "text-slate-300"
              }`}
            >
              {item.deadline
                ? `${item.deadline}${item.deadline_verified ? " ✓" : ""}`
                : "Not specified"}
            </span>
          </div>
        </div>

        {/* Eligibility Explanation & Specific Reasons */}
        <div className="mt-2.5 rounded-xl border border-slate-800/80 bg-[#0c1424] p-2.5 text-[11px]">
          <p className="font-semibold text-slate-200">
            Eligibility Reasons
          </p>
          <ul className="mt-1 space-y-1 text-slate-300">
            {(showAllCriteria ? reasons : reasons.slice(0, 3)).map((r, idx) => (
              <li
                key={idx}
                className={
                  r.startsWith("Not eligible")
                    ? "text-red-300"
                    : r.startsWith("Eligible")
                    ? "text-emerald-300"
                    : "text-amber-200/90"
                }
              >
                • {r}
              </li>
            ))}
          </ul>
          {(reasons.length > 3 || checkedCriteria.length > 0) && (
            <button
              type="button"
              onClick={() => setShowAllCriteria((v) => !v)}
              className="mt-1.5 text-[10px] font-bold text-indigo-400 hover:text-indigo-300"
            >
              {showAllCriteria ? "Hide full criteria" : "Inspect checked criteria →"}
            </button>
          )}
          {showAllCriteria && checkedCriteria.length > 0 && (
            <div className="mt-2 space-y-1 border-t border-slate-800 pt-2">
              {checkedCriteria.map((c, idx) => (
                <div
                  key={idx}
                  className="flex items-start justify-between gap-2 text-[10px] text-slate-400"
                >
                  <span>
                    <strong className="text-slate-200">{c.criterion}:</strong>{" "}
                    Req {c.requirement} · You {c.student_value}
                  </span>
                  <span
                    className={`shrink-0 font-bold ${
                      c.result === "Passed"
                        ? "text-emerald-400"
                        : c.result === "Failed"
                        ? "text-red-400"
                        : "text-amber-300"
                    }`}
                  >
                    {c.result}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Footer: Source, Application Link, Save/Unsave, Application Tracking */}
      <div className="mt-3.5 space-y-2.5 border-t border-slate-800/80 pt-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-400">
          <span className="truncate" title={item.source}>
            Source:{" "}
            <strong className="text-slate-300">
              {(item.sources_seen || []).length > 1
                ? item.sources_seen.join(" + ")
                : item.source}
            </strong>
          </span>
          {item.discovered_at && <span>Updated {formatDate(item.discovered_at)}</span>}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              disabled={isBusy}
              onClick={() => onToggleSave(item)}
              className={`rounded-lg border px-2.5 py-1 text-[11px] font-bold transition disabled:opacity-50 ${
                item.is_saved
                  ? "border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-200 hover:bg-fuchsia-500/25"
                  : "border-slate-700 bg-[#101a2d] text-slate-200 hover:border-indigo-400 hover:text-white"
              }`}
            >
              {isBusy ? "..." : item.is_saved ? "★ Saved" : "☆ Save"}
            </button>

            <select
              aria-label={`Track application status for ${item.title}`}
              disabled={isBusy}
              value={item.application_status || ""}
              onChange={(e) => {
                if (e.target.value) onTrackStatus(item, e.target.value);
              }}
              className="rounded-lg border border-slate-700 bg-[#101a2d] px-2 py-1 text-[11px] font-semibold text-slate-200 outline-none focus:border-indigo-500 disabled:opacity-50"
            >
              <option value="">+ Track Status</option>
              {APPLICATION_STAGES.map((stage) => (
                <option key={stage} value={stage}>
                  {stage}
                </option>
              ))}
            </select>
          </div>

          {item.url && item.link_status !== "broken" ? (
            <a
              href={item.url}
              target="_blank"
              rel="noopener noreferrer"
              className="rounded-lg bg-indigo-500/20 px-2.5 py-1 text-[11px] font-bold text-indigo-300 transition hover:bg-indigo-500/35 hover:text-white"
            >
              Apply / Source ↗
            </a>
          ) : (
            <span className="text-[10px] text-slate-500">
              {item.link_status === "broken" ? "Broken link" : "No external link"}
            </span>
          )}
        </div>
      </div>
    </article>
  );
}

export default function OpportunitiesHub() {
  const [activeTab, setActiveTab] = useState("for_you");

  // Unified filters
  const [keyword, setKeyword] = useState("");
  const [branchFilter, setBranchFilter] = useState("");
  const [gradYearFilter, setGradYearFilter] = useState("");
  const [oppTypeFilter, setOppTypeFilter] = useState("");
  const [eligibilityFilter, setEligibilityFilter] = useState("");
  const [workMode, setWorkMode] = useState("");
  const [roleType, setRoleType] = useState("");
  const [compType, setCompType] = useState("");
  const [minStipend, setMinStipend] = useState("");
  const [minCtcLpa, setMinCtcLpa] = useState("");
  const [location, setLocation] = useState("");
  const [selectedSearchId, setSelectedSearchId] = useState("");
  const [page, setPage] = useState(1);

  const [items, setItems] = useState([]);
  const [counts, setCounts] = useState({});
  const [excludedNotEligible, setExcludedNotEligible] = useState(0);
  const [excludedExpired, setExcludedExpired] = useState(0);
  const [profileSummary, setProfileSummary] = useState(null);
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busyKey, setBusyKey] = useState("");

  // Side-by-side comparison tray
  const [compareItems, setCompareItems] = useState([]);

  // Debounce free-text and numeric filters to avoid firing requests on every keystroke
  const [debouncedFilters, setDebouncedFilters] = useState({
    keyword: "",
    location: "",
    branchFilter: "",
    minStipend: "",
    minCtcLpa: "",
  });
  const abortRef = useRef(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedFilters({
        keyword,
        location,
        branchFilter,
        minStipend,
        minCtcLpa,
      });
    }, 250);
    return () => clearTimeout(timer);
  }, [keyword, location, branchFilter, minStipend, minCtcLpa]);

  const loadData = useCallback(async () => {
    if (abortRef.current) {
      abortRef.current.abort();
    }
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError("");
    try {
      if (activeTab === "history") {
        const res = await fetchJobSearchHistory(
          {
            keyword: debouncedFilters.keyword,
            location: debouncedFilters.location,
            page,
            page_size: 15,
          },
          { signal: controller.signal }
        );
        if (abortRef.current !== controller) return;
        setItems(res.items || []);
        setTotal(res.total || 0);
        setTotalPages(res.total_pages || 1);
      } else if (selectedSearchId) {
        const res = await fetchDiscoveredOpportunities(
          {
            search_id: selectedSearchId,
            keyword: debouncedFilters.keyword,
            location: debouncedFilters.location,
            work_mode: workMode,
            role_type: roleType,
            min_stipend_inr: debouncedFilters.minStipend || undefined,
            page,
            page_size: 12,
          },
          { signal: controller.signal }
        );
        if (abortRef.current !== controller) return;
        setItems(res.items || []);
        setTotal(res.total || 0);
        setTotalPages(res.total_pages || 1);
      } else {
        const res = await fetchUnifiedOpportunities(
          {
            feed: activeTab,
            opportunity_type: oppTypeFilter || undefined,
            eligibility: eligibilityFilter || undefined,
            keyword: debouncedFilters.keyword || undefined,
            branch: debouncedFilters.branchFilter || undefined,
            graduation_year: gradYearFilter || undefined,
            work_mode: workMode || undefined,
            role_type: roleType || undefined,
            compensation_type: compType || undefined,
            min_stipend_inr: debouncedFilters.minStipend || undefined,
            min_ctc_lpa: debouncedFilters.minCtcLpa || undefined,
            location: debouncedFilters.location || undefined,
            page,
            page_size: 18,
          },
          { signal: controller.signal }
        );
        if (abortRef.current !== controller) return;
        setItems(res.items || []);
        setCounts(res.counts || {});
        setExcludedNotEligible(res.excluded_not_eligible_count || 0);
        setExcludedExpired(res.excluded_expired_count || 0);
        setProfileSummary(res.profile_summary || null);
        setTotal(res.total || 0);
        setTotalPages(res.total_pages || 1);
      }
    } catch (err) {
      if (isAbortError(err) || abortRef.current !== controller) return;
      setError(err.message || "Could not load opportunities from PostgreSQL.");
    } finally {
      if (abortRef.current === controller) {
        setLoading(false);
      }
    }
  }, [
    activeTab,
    selectedSearchId,
    oppTypeFilter,
    eligibilityFilter,
    debouncedFilters,
    gradYearFilter,
    workMode,
    roleType,
    compType,
    page,
  ]);

  useEffect(() => {
    loadData();
    return () => {
      if (abortRef.current) abortRef.current.abort();
    };
  }, [loadData]);

  function switchTab(nextTab) {
    setActiveTab(nextTab);
    setSelectedSearchId("");
    setPage(1);
    setNotice("");
    setError("");
  }

  function handleResetFilters() {
    setKeyword("");
    setBranchFilter("");
    setGradYearFilter("");
    setOppTypeFilter("");
    setEligibilityFilter("");
    setWorkMode("");
    setRoleType("");
    setCompType("");
    setMinStipend("");
    setMinCtcLpa("");
    setLocation("");
    setDebouncedFilters({
      keyword: "",
      location: "",
      branchFilter: "",
      minStipend: "",
      minCtcLpa: "",
    });
    setSelectedSearchId("");
    setPage(1);
  }

  async function handleToggleSave(item) {
    setError("");
    setNotice("");
    setBusyKey(item.opportunity_key);
    try {
      if (item.is_saved && item.saved_opportunity_id) {
        await deleteSavedOpportunity(item.saved_opportunity_id);
        setNotice(`Removed "${item.title}" from Saved Opportunities.`);
      } else {
        const res = await createSavedOpportunity({
          title: item.title,
          company: item.company || "Company not listed",
          location: item.location !== "Not specified" ? item.location : undefined,
          description: item.description || undefined,
          salary:
            item.compensation_display && item.compensation_display !== "Not disclosed"
              ? item.compensation_display
              : undefined,
          employment_type: item.employment_type || item.role_type || undefined,
          source: item.source || undefined,
          opportunity_type: item.opportunity_type || "OFF_CAMPUS",
          url: item.url && item.url.startsWith("http") ? item.url : undefined,
          application_deadline: item.deadline || undefined,
        });
        setNotice(
          res.created
            ? `Saved "${item.title}" at ${item.company} permanently.`
            : `"${item.title}" is already saved.`
        );
      }
      await loadData();
    } catch (err) {
      setError(err.message || "Could not update saved opportunity.");
    } finally {
      setBusyKey("");
    }
  }

  async function handleTrackStatus(item, nextStatus) {
    setError("");
    setNotice("");
    setBusyKey(item.opportunity_key);
    try {
      if (item.application_id) {
        await appendApplicationEvent(item.application_id, {
          status: nextStatus,
          notes: `Updated from Unified Opportunities Hub (${item.opportunity_type_label}).`,
        });
      } else {
        await createOrUpdateApplication({
          company: item.company || "Company",
          role: item.title,
          status: nextStatus,
          notice_id: item.notice_id || undefined,
          application_url:
            item.url && item.url.startsWith("http") ? item.url : undefined,
          deadline: item.deadline || undefined,
          notes: `Tracked from Unified Opportunities Hub (${item.opportunity_type_label}).`,
        });
      }
      setNotice(`Application status for "${item.title}" updated to ${nextStatus}.`);
      await loadData();
    } catch (err) {
      setError(err.message || "Could not update application status.");
    } finally {
      setBusyKey("");
    }
  }

  function toggleCompare(item) {
    const key = item.opportunity_key || item.id;
    setCompareItems((prev) => {
      const exists = prev.some((x) => (x.opportunity_key || x.id) === key);
      if (exists) return prev.filter((x) => (x.opportunity_key || x.id) !== key);
      if (prev.length >= 4) return prev;
      return [...prev, item];
    });
  }

  // In "For You", group clearly into Eligible, Conditionally Eligible & Clarification, and Unknown
  const forYouSections =
    activeTab === "for_you" && !selectedSearchId
      ? [
          {
            id: "eligible",
            title: "Eligible Opportunities",
            subtitle: "All known mandatory criteria match your academic profile.",
            badgeCls: "text-emerald-300",
            rows: items.filter((x) => x.eligibility?.verdict === "eligible"),
          },
          {
            id: "cond_clarify",
            title: "Conditionally Eligible & Needs Clarification",
            subtitle:
              "Check stated conditions, officer review items, or missing academic fields on your profile.",
            badgeCls: "text-amber-300",
            rows: items.filter(
              (x) =>
                x.eligibility?.verdict === "conditionally_eligible" ||
                x.eligibility?.verdict === "needs_clarification"
            ),
          },
          {
            id: "unknown",
            title: "Relevant Opportunities (Eligibility Unverified)",
            subtitle:
              "External or partial listings without full structured cutoffs — verify criteria on the official source.",
            badgeCls: "text-slate-300",
            rows: items.filter(
              (x) =>
                !x.eligibility?.verdict || x.eligibility?.verdict === "unknown"
            ),
          },
        ].filter((sec) => sec.rows.length > 0)
      : null;

  function getTabCount(tabId) {
    if (tabId === "history") return null;
    if (typeof counts[tabId] === "number") return counts[tabId];
    return null;
  }

  return (
    <section className="space-y-6" aria-label="Unified Personalized Opportunities Hub">
      {/* Header & Profile Context */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-400">
            Unified Campus & Off-Campus Intelligence · Deterministic Eligibility
          </p>
          <h2 className="mt-1 text-2xl font-extrabold text-white">
            Opportunities Hub
          </h2>
          <p className="mt-1 text-sm text-slate-400">
            One personalized feed combining Officer-published campus drives (On-Campus & Pool-Campus)
            with internet-discovered Off-Campus openings.
          </p>
          {profileSummary && (
            <p className="mt-1.5 text-xs text-slate-300">
              Personalized for:{" "}
              <strong className="text-indigo-300">
                {profileSummary.degree || "Degree"} · {profileSummary.branch} · Batch{" "}
                {profileSummary.graduation_year || "—"} · CGPA {profileSummary.cgpa} (
                {profileSummary.grading_scale || "10.0"} scale) ·{" "}
                {profileSummary.active_backlogs} active backlog(s)
              </strong>
            </p>
          )}
        </div>

        {/* Unified Feed Tabs */}
        <div
          role="tablist"
          aria-label="Opportunities feed views"
          className="flex flex-wrap gap-1.5 rounded-xl border border-slate-800 bg-[#101a2d] p-1"
        >
          {FEED_TABS.map(([key, label]) => {
            const countVal = getTabCount(key);
            return (
              <button
                key={key}
                role="tab"
                aria-selected={activeTab === key}
                type="button"
                onClick={() => switchTab(key)}
                className={`rounded-lg px-3 py-1.5 text-xs font-bold transition ${
                  activeTab === key
                    ? "bg-indigo-500 text-white shadow"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                {label}
                {countVal !== null && (
                  <span
                    className={`ml-1.5 rounded-full px-1.5 py-0.5 text-[10px] ${
                      activeTab === key
                        ? "bg-white/20 text-white"
                        : "bg-slate-800 text-slate-300"
                    }`}
                  >
                    {countVal}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </div>

      {/* Personalized Feed Transparency Notice (Excluded Not-Eligible / Expired items) */}
      {activeTab === "for_you" &&
        !selectedSearchId &&
        (excludedNotEligible > 0 || excludedExpired > 0) && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#101a2d] px-4 py-3 text-xs text-slate-300">
            <span>
              Hidden from default <strong>For You</strong> feed:{" "}
              {excludedNotEligible > 0 && (
                <strong className="text-red-300">
                  {excludedNotEligible} ineligible
                </strong>
              )}
              {excludedNotEligible > 0 && excludedExpired > 0 ? " and " : ""}
              {excludedExpired > 0 && (
                <strong className="text-amber-300">
                  {excludedExpired} expired/closed
                </strong>
              )}{" "}
              opportunity(ies). Nothing is permanently removed.
            </span>
            <button
              type="button"
              onClick={() => switchTab("all")}
              className="rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-1 text-[11px] font-bold text-indigo-200 hover:bg-indigo-500/25"
            >
              View All Opportunities with Reasons →
            </button>
          </div>
        )}

      {/* Filter Bar */}
      <div className="rounded-2xl border border-slate-800 bg-[#101a2d] p-4 shadow-xl">
        <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-6">
          <input
            type="text"
            aria-label="Search by company, role, or keyword"
            value={keyword}
            onChange={(e) => {
              setKeyword(e.target.value);
              setPage(1);
            }}
            placeholder="Search company, role, skill..."
            className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-2 text-xs text-white outline-none placeholder:text-slate-500 focus:border-indigo-500 lg:col-span-2"
          />

          <input
            type="text"
            aria-label="Filter by location"
            value={location}
            onChange={(e) => {
              setLocation(e.target.value);
              setPage(1);
            }}
            placeholder="Location (e.g., Bangalore)"
            className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-2 text-xs text-white outline-none placeholder:text-slate-500 focus:border-indigo-500"
          />

          {activeTab !== "history" && (
            <>
              <input
                type="text"
                aria-label="Filter by branch"
                value={branchFilter}
                onChange={(e) => {
                  setBranchFilter(e.target.value);
                  setPage(1);
                }}
                placeholder="Branch (e.g., EE, CSE, ME)"
                className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-2 text-xs text-white outline-none placeholder:text-slate-500 focus:border-indigo-500"
              />

              <select
                aria-label="Filter by graduation year"
                value={gradYearFilter}
                onChange={(e) => {
                  setGradYearFilter(e.target.value);
                  setPage(1);
                }}
                className="rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-2 text-xs text-slate-200 outline-none focus:border-indigo-500"
              >
                <option value="">All Grad Years</option>
                {[2025, 2026, 2027, 2028, 2029, 2030].map((yr) => (
                  <option key={yr} value={yr}>
                    Batch {yr}
                  </option>
                ))}
              </select>

              <select
                aria-label="Filter by opportunity source type"
                value={oppTypeFilter}
                onChange={(e) => {
                  setOppTypeFilter(e.target.value);
                  setPage(1);
                }}
                className="rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-2 text-xs text-slate-200 outline-none focus:border-indigo-500"
              >
                <option value="">All Source Types</option>
                <option value="ON_CAMPUS">ON-CAMPUS</option>
                <option value="POOL_CAMPUS">POOL-CAMPUS</option>
                <option value="OFF_CAMPUS">OFF-CAMPUS</option>
                <option value="UNKNOWN">UNKNOWN (Review)</option>
              </select>
            </>
          )}
        </div>

        {activeTab !== "history" && (
          <div className="mt-2.5 grid gap-2.5 sm:grid-cols-2 lg:grid-cols-6">
            <select
              aria-label="Filter by eligibility verdict"
              value={eligibilityFilter}
              onChange={(e) => {
                setEligibilityFilter(e.target.value);
                setPage(1);
              }}
              className="rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-2 text-xs text-slate-200 outline-none focus:border-indigo-500"
            >
              <option value="">All Eligibility Verdicts</option>
              <option value="eligible">Eligible</option>
              <option value="conditionally_eligible">Conditionally Eligible</option>
              <option value="needs_clarification">Needs Clarification</option>
              <option value="unknown">Unknown / Unverified</option>
              <option value="not_eligible">Not Eligible</option>
            </select>

            <select
              aria-label="Work mode filter"
              value={workMode}
              onChange={(e) => {
                setWorkMode(e.target.value);
                setPage(1);
              }}
              className="rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-2 text-xs text-slate-200 outline-none focus:border-indigo-500"
            >
              <option value="">All Work Modes</option>
              <option value="Remote">Remote</option>
              <option value="Hybrid">Hybrid</option>
              <option value="Onsite">Onsite</option>
            </select>

            <select
              aria-label="Role type filter"
              value={roleType}
              onChange={(e) => {
                setRoleType(e.target.value);
                setPage(1);
              }}
              className="rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-2 text-xs text-slate-200 outline-none focus:border-indigo-500"
            >
              <option value="">All Role Types</option>
              <option value="Internship">Internship</option>
              <option value="Full-Time">Full-Time</option>
              <option value="Contract">Contract</option>
            </select>

            <select
              aria-label="Compensation type filter"
              value={compType}
              onChange={(e) => {
                setCompType(e.target.value);
                setPage(1);
              }}
              className="rounded-lg border border-slate-700 bg-[#0a1221] px-2.5 py-2 text-xs text-slate-200 outline-none focus:border-indigo-500"
            >
              <option value="">Any Compensation</option>
              <option value="stipend">Monthly Stipend</option>
              <option value="annual_ctc">Annual CTC</option>
              <option value="disclosed">Disclosed Only</option>
            </select>

            <input
              type="number"
              min="0"
              step="5000"
              aria-label="Minimum monthly stipend INR"
              value={minStipend}
              onChange={(e) => {
                setMinStipend(e.target.value);
                setPage(1);
              }}
              placeholder="Min Stipend (₹/mo)"
              className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-2 text-xs text-white outline-none placeholder:text-slate-500 focus:border-indigo-500"
            />

            <input
              type="number"
              min="0"
              step="1"
              aria-label="Minimum annual CTC LPA"
              value={minCtcLpa}
              onChange={(e) => {
                setMinCtcLpa(e.target.value);
                setPage(1);
              }}
              placeholder="Min CTC (LPA)"
              className="rounded-lg border border-slate-700 bg-[#0a1221] px-3 py-2 text-xs text-white outline-none placeholder:text-slate-500 focus:border-indigo-500"
            />
          </div>
        )}

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
          <div className="flex flex-wrap items-center gap-2">
            <span>
              Showing <strong className="text-white">{total}</strong>{" "}
              {activeTab === "history" ? "search run(s)" : "opportunity(ies)"}
            </span>
            {counts.duplicates_merged > 0 && activeTab !== "history" && (
              <span className="rounded-full border border-slate-700 bg-[#0a1221] px-2 py-0.5 text-[10px] text-slate-300">
                {counts.duplicates_merged} cross-provider duplicate(s) merged
              </span>
            )}
            {selectedSearchId && (
              <span className="rounded-full border border-indigo-400/30 bg-indigo-500/10 px-2.5 py-0.5 font-mono text-[11px] text-indigo-300">
                Search run: {selectedSearchId.slice(0, 8)}...
                <button
                  type="button"
                  onClick={() => setSelectedSearchId("")}
                  className="ml-1.5 text-slate-300 hover:text-white"
                >
                  ✕
                </button>
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleResetFilters}
              className="rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:border-indigo-400 hover:text-white"
            >
              Reset
            </button>
            <button
              type="button"
              onClick={loadData}
              disabled={loading}
              className="rounded-lg border border-slate-700 px-2.5 py-1 text-xs font-semibold text-slate-200 hover:border-indigo-400 hover:text-white disabled:opacity-50"
            >
              ↻ Refresh
            </button>
          </div>
        </div>
      </div>

      {notice && (
        <div
          role="status"
          className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs font-medium text-emerald-300"
        >
          ✓ {notice}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-300"
        >
          <span>{error}</span>
          <button
            type="button"
            disabled={loading}
            onClick={loadData}
            className="shrink-0 rounded-lg border border-red-400/40 bg-red-500/15 px-3 py-1 text-[11px] font-bold text-red-100 transition hover:bg-red-500/25 disabled:opacity-50"
          >
            {loading ? "Retrying..." : "Retry"}
          </button>
        </div>
      )}

      {/* Side-by-side comparison tray */}
      {compareItems.length >= 2 && (
        <div className="rounded-2xl border border-indigo-500/30 bg-[#101a2d] p-4 shadow-xl">
          <div className="mb-3 flex items-center justify-between">
            <p className="text-xs font-bold uppercase tracking-[0.18em] text-indigo-400">
              Side-by-Side Comparison ({compareItems.length} selected)
            </p>
            <button
              type="button"
              onClick={() => setCompareItems([])}
              className="text-xs text-slate-400 hover:text-white"
            >
              Clear selection
            </button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs text-slate-300">
              <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-500">
                <tr>
                  <th className="py-2 pr-3">Role & Company</th>
                  <th className="py-2 pr-3">Source Type</th>
                  <th className="py-2 pr-3">Location / Mode</th>
                  <th className="py-2 pr-3">Compensation</th>
                  <th className="py-2 pr-3">CGPA / Branches / Batch</th>
                  <th className="py-2 pr-3">Deadline</th>
                  <th className="py-2">Eligibility</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {compareItems.map((item, idx) => {
                  const eb = getEligibilityBadge(item.eligibility?.verdict);
                  return (
                    <tr key={item.opportunity_key || item.id || idx}>
                      <td className="py-2.5 pr-3 font-semibold text-white">
                        {item.title}
                        <div className="text-[11px] font-normal text-indigo-300">
                          {item.company}
                        </div>
                      </td>
                      <td className="py-2.5 pr-3 font-bold">
                        {item.opportunity_type_label || item.opportunity_type || "OFF-CAMPUS"}
                      </td>
                      <td className="py-2.5 pr-3">
                        {item.location || "Not specified"}
                        {item.work_mode && item.work_mode !== "Not specified"
                          ? ` (${item.work_mode})`
                          : ""}
                      </td>
                      <td className="py-2.5 pr-3">
                        {item.compensation_display || "Not disclosed"}
                      </td>
                      <td className="py-2.5 pr-3 text-[11px]">
                        <div>CGPA: {item.min_cgpa_display || "Not disclosed"}</div>
                        <div>Branches: {item.eligible_branches_display || "Unverified"}</div>
                        <div>Batch: {item.graduation_year_display || "Not specified"}</div>
                      </td>
                      <td className="py-2.5 pr-3">{item.deadline || "—"}</td>
                      <td className="py-2.5">
                        <span className={`rounded-full border px-2 py-0.5 text-[10px] font-bold ${eb.cls}`}>
                          {eb.label}
                        </span>
                        {item.eligibility?.reasons?.[0] && (
                          <div className="mt-1 text-[10px] text-slate-400">
                            {item.eligibility.reasons[0]}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Results Area */}
      {loading ? (
        <div className="flex items-center justify-center rounded-2xl border border-slate-800 bg-[#101a2d] py-16 text-sm text-slate-400">
          Loading personalized opportunities from PostgreSQL...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-slate-700 bg-[#101a2d]/60 p-12 text-center">
          <p className="text-sm font-semibold text-slate-200">
            No matching opportunities found
          </p>
          <p className="mt-1.5 text-xs text-slate-400">
            {activeTab === "for_you" && excludedNotEligible > 0
              ? `${excludedNotEligible} opportunity(ies) did not match your current eligibility criteria. Switch to All Opportunities to review their reasons.`
              : activeTab === "history"
              ? "Run a live search in Placement Chat to populate persistent search history."
              : "Try adjusting your filters, uploading a campus notice, or running a job search in Placement Chat."}
          </p>
        </div>
      ) : activeTab === "history" ? (
        <div className="space-y-3">
          {items.map((run) => (
            <div
              key={run.search_id}
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#101a2d] p-4 transition hover:border-indigo-500/40"
            >
              <div className="min-w-0 flex-1">
                <p className="text-sm font-bold text-white">{run.query}</p>
                <p className="mt-1 text-xs text-slate-400">
                  Provider: <strong className="text-indigo-300">{run.provider}</strong> ·{" "}
                  {formatDate(run.created_at)}
                  {typeof run.duration_ms === "number"
                    ? ` · ${Math.round(run.duration_ms)} ms`
                    : ""}
                </p>
                <div className="mt-2 flex flex-wrap gap-2 text-[11px]">
                  <span className="rounded border border-slate-700 bg-[#0a1221] px-2 py-0.5 text-slate-300">
                    Retrieved: {run.total_retrieved}
                  </span>
                  <span className="rounded border border-slate-700 bg-[#0a1221] px-2 py-0.5 text-slate-300">
                    Unique: {run.unique_count}
                  </span>
                  <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-emerald-300">
                    Relevant: {run.relevant_count}
                  </span>
                </div>
              </div>
              <button
                type="button"
                onClick={() => {
                  setSelectedSearchId(run.search_id);
                  setActiveTab("off_campus");
                  setPage(1);
                }}
                className="rounded-lg bg-indigo-500/20 px-3 py-2 text-xs font-semibold text-indigo-300 transition hover:bg-indigo-500/30 hover:text-white"
              >
                View run listings →
              </button>
            </div>
          ))}
        </div>
      ) : selectedSearchId ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {items.map((item, idx) => {
            const key = item.opportunity_key || item.id || idx;
            return (
              <JobCard
                key={key}
                job={item}
                retrievedAt={item.retrieved_at}
                compareSelected={compareItems.some((x) => (x.opportunity_key || x.id) === key)}
                onToggleCompare={toggleCompare}
              />
            );
          })}
        </div>
      ) : forYouSections ? (
        <div className="space-y-8">
          {forYouSections.map((sec) => (
            <div key={sec.id} className="space-y-3">
              <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-slate-800 pb-2">
                <div>
                  <h3 className={`text-sm font-extrabold uppercase tracking-wider ${sec.badgeCls}`}>
                    {sec.title} ({sec.rows.length})
                  </h3>
                  <p className="text-xs text-slate-400">{sec.subtitle}</p>
                </div>
              </div>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {sec.rows.map((item) => (
                  <UnifiedOpportunityCard
                    key={item.id}
                    item={item}
                    compareSelected={compareItems.some(
                      (x) => (x.opportunity_key || x.id) === (item.opportunity_key || item.id)
                    )}
                    onToggleCompare={toggleCompare}
                    onToggleSave={handleToggleSave}
                    onTrackStatus={handleTrackStatus}
                    busyKey={busyKey}
                  />
                ))}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {items.map((item) => (
            <UnifiedOpportunityCard
              key={item.id}
              item={item}
              compareSelected={compareItems.some(
                (x) => (x.opportunity_key || x.id) === (item.opportunity_key || item.id)
              )}
              onToggleCompare={toggleCompare}
              onToggleSave={handleToggleSave}
              onTrackStatus={handleTrackStatus}
              busyKey={busyKey}
            />
          ))}
        </div>
      )}

      {/* Pagination */}
      {totalPages > 1 && (
        <div className="flex items-center justify-center gap-3 pt-2">
          <button
            type="button"
            disabled={page <= 1}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
            className="rounded-lg border border-slate-700 bg-[#101a2d] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-indigo-400 disabled:opacity-40"
          >
            ← Previous
          </button>
          <span className="text-xs text-slate-400">
            Page <strong className="text-white">{page}</strong> of{" "}
            <strong className="text-white">{totalPages}</strong>
          </span>
          <button
            type="button"
            disabled={page >= totalPages}
            onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
            className="rounded-lg border border-slate-700 bg-[#101a2d] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-indigo-400 disabled:opacity-40"
          >
            Next →
          </button>
        </div>
      )}
    </section>
  );
}
