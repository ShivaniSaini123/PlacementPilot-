function formatRuleLabel(rule) {
  if (!rule) return "Criterion";
  return String(rule)
    .replace(/_/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

export default function EligibilityCard({ eligibility }) {
  if (!eligibility) return null;

  const verdict =
    eligibility.verdict ||
    (eligibility.eligible === true
      ? "eligible"
      : eligibility.eligible === false
      ? "not_eligible"
      : "unknown");

  const containerStyle =
    verdict === "eligible"
      ? "border-emerald-500/30 bg-emerald-500/5"
      : verdict === "not_eligible"
      ? "border-red-500/30 bg-red-500/5"
      : "border-amber-500/30 bg-amber-500/5";

  const badgeStyle =
    verdict === "eligible"
      ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-300"
      : verdict === "not_eligible"
      ? "border-red-400/30 bg-red-400/10 text-red-300"
      : "border-amber-400/30 bg-amber-400/10 text-amber-300";

  const badgeLabel =
    verdict === "eligible"
      ? "ELIGIBLE (VERIFIED)"
      : verdict === "not_eligible"
      ? "NOT ELIGIBLE (VERIFIED)"
      : "UNKNOWN / UNVERIFIED";

  return (
    <div className={`mt-3 rounded-xl border p-4 ${containerStyle}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="text-[11px] font-bold uppercase tracking-[0.18em] text-slate-400">
            Deterministic Eligibility Evaluation
          </p>
          <p className="mt-1 text-xs font-semibold text-white">
            {eligibility.summary}
          </p>
          {eligibility.criteria_source && (
            <p className="mt-1 text-[11px] text-slate-400">
              Criteria source: {eligibility.criteria_source}
            </p>
          )}
        </div>
        <span
          className={`inline-flex rounded-full border px-2.5 py-1 text-[11px] font-bold tracking-wide ${badgeStyle}`}
        >
          {badgeLabel}
        </span>
      </div>

      {Array.isArray(eligibility.checked_conditions) &&
        eligibility.checked_conditions.length > 0 && (
          <div className="mt-3 space-y-2">
            {eligibility.checked_conditions.map((condition, idx) => (
              <div
                key={condition.rule || idx}
                className="rounded-lg border border-slate-800 bg-[#0a1221] p-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-xs font-semibold text-slate-100">
                    {formatRuleLabel(condition.rule)}
                  </p>
                  <span
                    className={`rounded-full border px-2 py-0.5 text-[10px] font-bold uppercase ${
                      condition.passed
                        ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-300"
                        : "border-red-400/30 bg-red-400/10 text-red-300"
                    }`}
                  >
                    {condition.passed ? "PASS" : "FAIL"}
                  </span>
                </div>
                <p className="mt-1 text-[11px] text-slate-400">
                  Student: <strong className="text-slate-200">{condition.student_value}</strong>{" "}
                  · Required: <strong className="text-slate-200">{condition.required_value}</strong>
                </p>
                <p className="mt-1 text-xs text-slate-300">
                  {condition.explanation}
                </p>
              </div>
            ))}
          </div>
        )}

      {Array.isArray(eligibility.missing_information) &&
        eligibility.missing_information.length > 0 && (
          <div className="mt-3 rounded-lg border border-amber-500/20 bg-amber-500/10 p-3">
            <p className="text-[11px] font-bold uppercase tracking-wider text-amber-300">
              Missing / Unverified Criteria
            </p>
            <ul className="mt-1.5 list-disc space-y-1 pl-4 text-xs text-amber-200">
              {eligibility.missing_information.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ul>
          </div>
        )}

      {Array.isArray(eligibility.rejection_reasons) &&
        eligibility.rejection_reasons.length > 0 && (
          <div className="mt-3 rounded-lg border border-red-500/20 bg-red-500/10 p-3">
            <p className="text-[11px] font-bold uppercase tracking-wider text-red-300">
              Rejection Reasons
            </p>
            <ul className="mt-1.5 list-disc space-y-1 pl-4 text-xs text-red-200">
              {eligibility.rejection_reasons.map((reason, idx) => (
                <li key={idx}>{reason}</li>
              ))}
            </ul>
          </div>
        )}
    </div>
  );
}
