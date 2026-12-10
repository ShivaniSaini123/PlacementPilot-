import { useCallback, useEffect, useState } from "react";
import {
  changePassword,
  fetchStudentDashboard,
  updateStudentProfile,
} from "../services/agentApi.js";

function VerdictPill({ verdict }) {
  const styles = {
    eligible: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
    conditionally_eligible: "border-sky-500/30 bg-sky-500/10 text-sky-300",
    needs_clarification: "border-amber-500/30 bg-amber-500/10 text-amber-300",
    not_eligible: "border-red-500/30 bg-red-500/10 text-red-300",
    unknown: "border-slate-700 bg-slate-800 text-slate-300",
  };
  return (
    <span
      className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold capitalize ${
        styles[verdict] || styles.unknown
      }`}
    >
      {String(verdict || "unknown").replace(/_/g, " ")}
    </span>
  );
}

export default function StudentDashboard({ authIdentity, onNavigateTab }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  // Quick profile editor
  const [editingProfile, setEditingProfile] = useState(false);
  const [profForm, setProfForm] = useState({
    full_name: "",
    student_identifier: "",
    degree: "",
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
  const [profMsg, setProfMsg] = useState("");

  // Password change
  const [curPass, setCurPass] = useState("");
  const [newPass, setNewPass] = useState("");
  const [passMsg, setPassMsg] = useState("");

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await fetchStudentDashboard();
      setData(res);
      if (res?.profile) {
        setProfForm({
          full_name: res.student?.full_name || "",
          student_identifier: res.profile.student_identifier || "",
          degree: res.profile.degree || "",
          branch: res.profile.branch || "",
          graduation_year: String(res.profile.graduation_year || "2027"),
          cgpa: String(res.profile.cgpa ?? ""),
          grading_scale: res.profile.grading_scale || "10.0",
          active_backlogs: String(res.profile.active_backlogs ?? "0"),
          historical_backlogs:
            res.profile.historical_backlogs !== null && res.profile.historical_backlogs !== undefined
              ? String(res.profile.historical_backlogs)
              : "",
          class_10_percentage:
            res.profile.class_10_percentage !== null && res.profile.class_10_percentage !== undefined
              ? String(res.profile.class_10_percentage)
              : "",
          class_12_percentage:
            res.profile.class_12_percentage !== null && res.profile.class_12_percentage !== undefined
              ? String(res.profile.class_12_percentage)
              : "",
          education_gap_years:
            res.profile.education_gap_years !== null && res.profile.education_gap_years !== undefined
              ? String(res.profile.education_gap_years)
              : "",
        });
      }
    } catch (err) {
      setError(err.message || "Could not load student dashboard.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDashboard();
  }, [loadDashboard]);

  async function handleSaveProfile(e) {
    e.preventDefault();
    setProfMsg("");
    try {
      await updateStudentProfile({
        full_name: profForm.full_name.trim(),
        student_identifier: profForm.student_identifier.trim() || null,
        degree: profForm.degree.trim(),
        branch: profForm.branch.trim(),
        graduation_year: Number(profForm.graduation_year),
        cgpa: Number(profForm.cgpa),
        grading_scale: profForm.grading_scale || "10.0",
        active_backlogs: Number(profForm.active_backlogs || 0),
        historical_backlogs:
          profForm.historical_backlogs !== "" ? Number(profForm.historical_backlogs) : null,
        class_10_percentage:
          profForm.class_10_percentage !== "" ? Number(profForm.class_10_percentage) : null,
        class_12_percentage:
          profForm.class_12_percentage !== "" ? Number(profForm.class_12_percentage) : null,
        education_gap_years:
          profForm.education_gap_years !== "" ? Number(profForm.education_gap_years) : null,
      });
      setProfMsg("Profile updated and notice eligibility recalculated.");
      setEditingProfile(false);
      await loadDashboard();
    } catch (err) {
      setProfMsg(err.message || "Could not update profile.");
    }
  }

  async function handleChangePassword(e) {
    e.preventDefault();
    setPassMsg("");
    try {
      await changePassword({
        current_password: curPass,
        new_password: newPass,
      });
      setCurPass("");
      setNewPass("");
      setPassMsg("Password updated securely.");
    } catch (err) {
      setPassMsg(err.message || "Password change failed.");
    }
  }

  if (loading) {
    return (
      <div className="rounded-2xl border border-slate-800 bg-[#0d1628] p-8 text-sm text-slate-400">
        Loading your personalized placement dashboard...
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-2xl border border-red-500/30 bg-red-500/10 p-6 text-sm text-red-200">
        {error}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header banner */}
      <div className="rounded-2xl border border-slate-800 bg-[#0d1628] p-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-400">
              {data?.student?.institution_name || authIdentity?.institution?.institution_name} ·{" "}
              {data?.student?.institution_code || authIdentity?.institution?.institution_code}
            </p>
            <h2 className="mt-1 text-2xl font-extrabold text-white">
              Welcome, {data?.student?.full_name || authIdentity?.user?.full_name}
            </h2>
            <p className="mt-1 text-xs text-slate-400">
              {data?.profile
                ? `${data.profile.degree || "Degree"} · ${data.profile.branch} · Batch ${data.profile.graduation_year || "—"} · CGPA ${data.profile.cgpa} · ${data.profile.active_backlogs} active backlog(s)`
                : "Complete your academic profile to unlock automatic eligibility checks."}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setEditingProfile((v) => !v)}
              className="rounded-xl border border-indigo-500/40 bg-indigo-500/15 px-3.5 py-2 text-xs font-bold text-indigo-200 hover:bg-indigo-500/25"
            >
              {editingProfile ? "Close Profile Editor" : "Edit My Profile"}
            </button>
            <button
              type="button"
              onClick={() => onNavigateTab("notices")}
              className="rounded-xl bg-indigo-500 px-3.5 py-2 text-xs font-bold text-white hover:bg-indigo-400"
            >
              Open Notice Intelligence
            </button>
          </div>
        </div>

        {/* Profile completion bar */}
        <div className="mt-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Profile completion</span>
            <span className="font-bold text-white">{data?.profile_completion_pct ?? 0}%</span>
          </div>
          <div className="mt-1.5 h-2 overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full bg-indigo-500 transition-all"
              style={{ width: `${data?.profile_completion_pct ?? 0}%` }}
            />
          </div>
        </div>

        {profMsg && (
          <p className="mt-3 text-xs font-medium text-emerald-300">{profMsg}</p>
        )}

        {editingProfile && (
          <form
            onSubmit={handleSaveProfile}
            className="mt-4 grid gap-3 rounded-xl border border-slate-800 bg-[#0a1221] p-4 sm:grid-cols-3"
          >
            <input
              type="text"
              value={profForm.full_name}
              onChange={(e) => setProfForm({ ...profForm, full_name: e.target.value })}
              placeholder="Full name"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <input
              type="text"
              value={profForm.student_identifier}
              onChange={(e) => setProfForm({ ...profForm, student_identifier: e.target.value })}
              placeholder="Student / Roll ID"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <input
              type="text"
              value={profForm.degree}
              onChange={(e) => setProfForm({ ...profForm, degree: e.target.value })}
              placeholder="Degree (e.g. B.Tech)"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <input
              type="text"
              value={profForm.branch}
              onChange={(e) => setProfForm({ ...profForm, branch: e.target.value })}
              placeholder="Branch"
              required
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <input
              type="number"
              value={profForm.graduation_year}
              onChange={(e) => setProfForm({ ...profForm, graduation_year: e.target.value })}
              placeholder="Graduation Year"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <div className="flex gap-2">
              <input
                type="number"
                step="0.01"
                value={profForm.cgpa}
                onChange={(e) => setProfForm({ ...profForm, cgpa: e.target.value })}
                placeholder="CGPA / CPI"
                required
                className="w-1/2 rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
              />
              <select
                aria-label="Grading scale"
                value={profForm.grading_scale}
                onChange={(e) => setProfForm({ ...profForm, grading_scale: e.target.value })}
                className="w-1/2 rounded-lg border border-slate-700 bg-[#0d1628] px-2 py-2 text-xs text-white"
              >
                <option value="10.0">Scale: 10.0</option>
                <option value="4.0">Scale: 4.0</option>
              </select>
            </div>
            <input
              type="number"
              min="0"
              value={profForm.active_backlogs}
              onChange={(e) => setProfForm({ ...profForm, active_backlogs: e.target.value })}
              placeholder="Active Backlogs"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <input
              type="number"
              min="0"
              value={profForm.historical_backlogs}
              onChange={(e) => setProfForm({ ...profForm, historical_backlogs: e.target.value })}
              placeholder="Historical Backlogs (optional)"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <input
              type="number"
              step="0.1"
              min="0"
              max="100"
              value={profForm.class_10_percentage}
              onChange={(e) => setProfForm({ ...profForm, class_10_percentage: e.target.value })}
              placeholder="Class 10 % (optional)"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <input
              type="number"
              step="0.1"
              min="0"
              max="100"
              value={profForm.class_12_percentage}
              onChange={(e) => setProfForm({ ...profForm, class_12_percentage: e.target.value })}
              placeholder="Class 12 % (optional)"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <input
              type="number"
              min="0"
              max="20"
              value={profForm.education_gap_years}
              onChange={(e) => setProfForm({ ...profForm, education_gap_years: e.target.value })}
              placeholder="Education Gap Years (optional)"
              className="rounded-lg border border-slate-700 bg-[#0d1628] px-3 py-2 text-xs text-white"
            />
            <div className="sm:col-span-3">
              <button
                type="submit"
                className="rounded-lg bg-indigo-500 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-400"
              >
                Save Profile & Recalculate Eligibility
              </button>
            </div>
          </form>
        )}
      </div>

      {/* KPI cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {[
          ["Eligible Notices", data?.eligible_count ?? 0, `of ${data?.total_visible_notices ?? 0} visible`],
          ["Upcoming Deadlines", data?.upcoming_deadlines?.length ?? 0, "confirmed notice dates"],
          ["Pending Action Tasks", data?.pending_tasks_count ?? 0, "personal checklist items"],
          ["My Applications", data?.total_applications ?? 0, "tracked across 10 stages"],
        ].map(([label, val, sub]) => (
          <div key={label} className="rounded-2xl border border-slate-800 bg-[#0d1628] p-5">
            <p className="text-xs font-semibold text-slate-400">{label}</p>
            <p className="mt-2 text-3xl font-extrabold text-white">{val}</p>
            <p className="mt-1 text-[11px] text-slate-500">{sub}</p>
          </div>
        ))}
      </div>

      {/* Main grid */}
      <div className="grid gap-6 lg:grid-cols-2">
        {/* Eligible opportunities & recent notices */}
        <div className="rounded-2xl border border-slate-800 bg-[#0d1628] p-5">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-bold text-white">Recent Campus & Personal Notices</h3>
            <button
              type="button"
              onClick={() => onNavigateTab("notices")}
              className="text-xs font-semibold text-indigo-400 hover:text-indigo-300"
            >
              View all →
            </button>
          </div>
          <div className="mt-4 space-y-2.5">
            {(data?.recent_notices || []).length === 0 ? (
              <p className="text-xs text-slate-500">
                No notices visible yet. Published institution notices from your Placement Officer will appear here automatically.
              </p>
            ) : (
              data.recent_notices.map((n) => (
                <div
                  key={n.notice_id}
                  className="rounded-xl border border-slate-800 bg-[#0a1221] p-3.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-sm font-bold text-white">
                      {n.company_name || n.title}
                      {n.role_title ? ` — ${n.role_title}` : ""}
                    </p>
                    <VerdictPill verdict={n.verdict} />
                  </div>
                  <p className="mt-1 text-xs text-slate-400">{n.explanation}</p>
                  <p className="mt-1 text-[11px] text-slate-500">
                    {n.visibility === "institution_published" ? "Institution Notice" : "Personal Upload"}
                    {n.deadline_iso ? ` · Deadline: ${n.deadline_iso}` : ""}
                  </p>
                </div>
              ))
            )}
          </div>
        </div>

        {/* Pending tasks + Upcoming deadlines */}
        <div className="space-y-6">
          <div className="rounded-2xl border border-slate-800 bg-[#0d1628] p-5">
            <h3 className="text-sm font-bold text-white">Pending Action Tasks</h3>
            <div className="mt-3 space-y-2">
              {(data?.pending_tasks || []).length === 0 ? (
                <p className="text-xs text-slate-500">No pending action tasks right now.</p>
              ) : (
                data.pending_tasks.map((t) => (
                  <div
                    key={t.task_id}
                    className="flex items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0a1221] px-3.5 py-2.5"
                  >
                    <div>
                      <p className="text-xs font-semibold text-white">{t.title}</p>
                      <p className="text-[11px] text-slate-400">
                        {t.company_name} · {t.due_date ? `Due ${t.due_date}` : "No deadline specified"}
                      </p>
                    </div>
                    <span className="rounded-full border border-slate-700 px-2 py-0.5 text-[10px] font-bold uppercase text-slate-300">
                      {t.priority}
                    </span>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="rounded-2xl border border-slate-800 bg-[#0d1628] p-5">
            <h3 className="text-sm font-bold text-white">Campus Announcements</h3>
            <div className="mt-3 space-y-2">
              {(data?.announcements || []).length === 0 ? (
                <p className="text-xs text-slate-500">No campus announcements published yet.</p>
              ) : (
                data.announcements.map((a) => (
                  <div
                    key={a.announcement_id}
                    className="rounded-xl border border-slate-800 bg-[#0a1221] p-3"
                  >
                    <p className="text-xs font-bold text-white">{a.title}</p>
                    <p className="mt-1 text-xs text-slate-300">{a.body}</p>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Account security card */}
      <div className="rounded-2xl border border-slate-800 bg-[#0d1628] p-5">
        <h3 className="text-sm font-bold text-white">Account Security</h3>
        <form onSubmit={handleChangePassword} className="mt-3 flex flex-wrap items-end gap-3">
          <input
            type="password"
            value={curPass}
            onChange={(e) => setCurPass(e.target.value)}
            required
            placeholder="Current password"
            className="rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-xs text-white"
          />
          <input
            type="password"
            value={newPass}
            onChange={(e) => setNewPass(e.target.value)}
            required
            placeholder="New strong password"
            className="rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-xs text-white"
          />
          <button
            type="submit"
            className="rounded-xl border border-slate-700 bg-slate-800 px-3.5 py-2 text-xs font-bold text-white hover:bg-slate-700"
          >
            Update Password
          </button>
          {passMsg && <span className="text-xs text-indigo-300">{passMsg}</span>}
        </form>
      </div>
    </div>
  );
}
