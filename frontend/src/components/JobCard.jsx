import { useState } from "react";

function formatTimestamp(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

function getExperienceBadgeClass(level) {
  if (level === "entry_or_internship") {
    return "border-emerald-500/30 bg-emerald-500/10 text-emerald-300";
  }
  if (level === "experienced") {
    return "border-amber-500/30 bg-amber-500/10 text-amber-300";
  }
  return "border-slate-700 bg-[#101a2d] text-slate-400";
}

function getCompensationBadgeClass(compType) {
  if (compType === "stipend" || compType === "monthly_salary") {
    return "border-emerald-500/25 bg-emerald-500/10 text-emerald-300";
  }
  if (compType === "annual_salary") {
    return "border-sky-500/25 bg-sky-500/10 text-sky-300";
  }
  return "border-slate-800 bg-[#101a2d] text-slate-500";
}

function getDiscoveryBadge(job, isSavedCard, isLive) {
  if (!isLive) {
    return {
      label: "Sample data",
      cls: "border-amber-500/30 bg-amber-500/10 text-amber-300",
    };
  }
  if (isSavedCard || job.discovery_status === "saved") {
    return {
      label: "Saved",
      cls: "border-indigo-400/35 bg-indigo-500/15 text-indigo-200",
    };
  }
  if (job.is_historical || job.discovery_status === "previously_discovered") {
    return {
      label: "Previously discovered",
      cls: "border-sky-400/30 bg-sky-500/10 text-sky-300",
    };
  }
  return {
    label: "New live listing",
    cls: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  };
}

export default function JobCard({
  job,
  index,
  retrievedAt,
  onQuickAction,
  onDirectSave,
  onDelete,
  compareSelected = false,
  onToggleCompare,
}) {
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [savingDirect, setSavingDirect] = useState(false);

  if (!job) return null;

  const isLive = job.is_live_result !== false;
  const roleType =
    job.role_type && job.role_type !== "Not specified"
      ? job.role_type
      : job.employment_type || "Type not specified";
  const workMode =
    job.work_mode && job.work_mode !== "Not specified" ? job.work_mode : null;
  const expRequirement = job.experience_requirement || "Experience not specified";
  const compDisplay =
    job.compensation_display || job.salary || "Not disclosed";
  const compPeriod =
    job.compensation_period && job.compensation_period !== "unknown"
      ? job.compensation_period
      : null;
  const technologies = Array.isArray(job.technologies) ? job.technologies : [];
  const gradEligibility = job.graduation_year_eligibility || "Not specified";
  const branchEligibility = job.eligibility_verified
    ? "Eligibility verified"
    : job.branch_cgpa_eligibility || "Unknown / Not verified";
  const retrievedLabel = formatTimestamp(retrievedAt || job.retrieved_at);
  const postedLabel = formatTimestamp(job.updated_at || job.posted_at);
  const linkStatus = job.link_status || (job.url ? "valid" : "unavailable");
  const isSavedCard = Boolean(job.is_saved || job.saved_at);
  const discoveryBadge = getDiscoveryBadge(job, isSavedCard, isLive);

  async function handleDirectSaveClick() {
    if (!onDirectSave || savingDirect) return;
    setSavingDirect(true);
    try {
      await onDirectSave(job);
    } finally {
      setSavingDirect(false);
    }
  }

  return (
    <article className="flex flex-col justify-between rounded-xl border border-slate-800 bg-[#0a1221] p-4 transition hover:border-indigo-500/40">
      <div>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              {onToggleCompare && (
                <input
                  type="checkbox"
                  aria-label={`Select ${job.title} for comparison`}
                  checked={compareSelected}
                  onChange={() => onToggleCompare(job)}
                  className="h-3.5 w-3.5 cursor-pointer rounded border-slate-600 accent-indigo-500"
                />
              )}
              {typeof index === "number" && (
                <span className="inline-flex h-5 min-w-[20px] items-center justify-center rounded bg-indigo-500/20 px-1.5 font-mono text-[10px] font-bold text-indigo-300">
                  #{index}
                </span>
              )}
              <h4 className="text-sm font-bold text-white">{job.title}</h4>
            </div>
            <p className="mt-0.5 text-xs font-medium text-indigo-300">
              {job.company || "Company not listed"}
            </p>
          </div>
          <span
            className={`shrink-0 rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${discoveryBadge.cls}`}
          >
            {discoveryBadge.label}
          </span>
        </div>

        {/* Core metadata badges */}
        <div className="mt-2.5 flex flex-wrap gap-1.5 text-[11px]">
          <span className="rounded-md border border-slate-800 bg-[#101a2d] px-2 py-0.5 text-slate-300">
            {job.location || "Location not specified"}
          </span>
          {workMode && (
            <span className="rounded-md border border-cyan-500/25 bg-cyan-500/10 px-2 py-0.5 text-cyan-200">
              {workMode}
            </span>
          )}
          <span className="rounded-md border border-indigo-500/20 bg-indigo-500/10 px-2 py-0.5 text-indigo-200">
            {roleType}
          </span>
          <span
            className={`rounded-md border px-2 py-0.5 ${getExperienceBadgeClass(
              job.experience_level
            )}`}
          >
            {expRequirement}
          </span>
        </div>

        {/* Compensation, period, and link status */}
        <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
          <span
            className={`rounded-md border px-2 py-0.5 font-medium ${getCompensationBadgeClass(
              job.compensation_type
            )}`}
          >
            {compDisplay}
          </span>
          {compPeriod && (
            <span className="rounded-md border border-slate-800 bg-[#101a2d] px-2 py-0.5 text-[10px] uppercase tracking-wider text-slate-400">
              {compPeriod}
            </span>
          )}
          {linkStatus !== "valid" && (
            <span
              title={
                job.link_warning || "Verify link availability before applying."
              }
              className={`rounded-md border px-2 py-0.5 text-[10px] font-semibold ${
                linkStatus === "expired" || linkStatus === "broken"
                  ? "border-red-500/30 bg-red-500/10 text-red-300"
                  : "border-amber-500/30 bg-amber-500/10 text-amber-300"
              }`}
            >
              {linkStatus === "expired"
                ? "Likely expired"
                : linkStatus === "broken"
                ? "Broken link"
                : linkStatus === "possibly_expired"
                ? "Older listing"
                : "No direct link"}
            </span>
          )}
        </div>

        {/* Technology requirements */}
        {technologies.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1">
            {technologies.slice(0, 6).map((tech) => (
              <span
                key={tech}
                className="rounded border border-slate-700/80 bg-[#101a2d] px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
              >
                {tech}
              </span>
            ))}
          </div>
        )}

        {job.description && (
          <p className="mt-2.5 line-clamp-3 text-xs leading-5 text-slate-400">
            {job.description}
          </p>
        )}

        {/* Graduation-year & branch/CGPA eligibility clarity */}
        <div className="mt-2.5 space-y-1 rounded-lg border border-slate-800/80 bg-[#0d1627] px-2.5 py-2 text-[11px]">
          <p className="text-slate-400">
            <span className="font-semibold text-slate-300">Grad year:</span>{" "}
            {gradEligibility}
          </p>
          <p className="text-slate-400">
            <span className="font-semibold text-slate-300">Branch / CGPA:</span>{" "}
            <span
              className={
                job.eligibility_verified
                  ? "text-emerald-300"
                  : "text-amber-300/90"
              }
            >
              {branchEligibility}
            </span>
          </p>
        </div>
      </div>

      <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3">
        <div className="space-y-0.5 text-[10px] text-slate-500">
          <p>
            Source: {job.source || job.provider || "Jooble"}
            {postedLabel ? ` · Posted ${postedLabel}` : ""}
          </p>
          {retrievedLabel && <p>Retrieved: {retrievedLabel}</p>}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {onDirectSave && !isSavedCard && (
            <button
              type="button"
              disabled={savingDirect}
              onClick={handleDirectSaveClick}
              className="rounded-md border border-slate-700 bg-[#101a2d] px-2.5 py-1 text-[11px] font-semibold text-slate-300 transition hover:border-indigo-400 hover:text-white disabled:opacity-50"
            >
              {savingDirect ? "Saving..." : "Save"}
            </button>
          )}
          {!onDirectSave && onQuickAction && (
            <button
              type="button"
              onClick={() =>
                onQuickAction(
                  typeof index === "number"
                    ? `Save opportunity #${index}`
                    : `Save the opportunity "${job.title}" at "${job.company || "Unknown"}"${job.url ? ` (${job.url})` : ""} to my saved opportunities.`
                )
              }
              className="rounded-md border border-slate-700 bg-[#101a2d] px-2.5 py-1 text-[11px] font-semibold text-slate-300 transition hover:border-indigo-400 hover:text-white"
            >
              Save
            </button>
          )}
          {onDelete && !confirmDelete && (
            <button
              type="button"
              onClick={() => setConfirmDelete(true)}
              className="rounded-md border border-red-500/30 bg-red-500/10 px-2.5 py-1 text-[11px] font-semibold text-red-300 transition hover:bg-red-500/20"
            >
              Remove
            </button>
          )}
          {onDelete && confirmDelete && (
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => {
                  setConfirmDelete(false);
                  onDelete(job);
                }}
                className="rounded-md bg-red-500 px-2 py-1 text-[10px] font-bold text-white hover:bg-red-400"
              >
                Confirm
              </button>
              <button
                type="button"
                onClick={() => setConfirmDelete(false)}
                className="rounded-md border border-slate-700 px-2 py-1 text-[10px] text-slate-300 hover:text-white"
              >
                Cancel
              </button>
            </div>
          )}
          {job.url && (
            <a
              href={job.url}
              target="_blank"
              rel="noopener noreferrer"
              className="rounded-md bg-indigo-500/20 px-2.5 py-1 text-[11px] font-semibold text-indigo-300 transition hover:bg-indigo-500/30 hover:text-white"
            >
              Open listing ↗
            </a>
          )}
        </div>
      </div>
    </article>
  );
}
