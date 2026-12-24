export function parseOptionalReviewNumber(raw, fieldLabel = "Value") {
  const s = String(raw ?? "").trim();
  if (s === "") {
    return { value: null, error: null };
  }
  const num = Number(s);
  if (!Number.isFinite(num) || num < 0) {
    return {
      value: null,
      error: `${fieldLabel} must be a valid non-negative number.`,
    };
  }
  return { value: num, error: null };
}

export function resolveReviewCompensation({
  annual_ctc_lpa,
  annual_ctc_min_lpa,
  annual_ctc_max_lpa,
  monthly_stipend_inr,
  base_salary_lpa,
} = {}) {
  const parsedStipend = parseOptionalReviewNumber(
    monthly_stipend_inr,
    "Monthly Stipend (INR)"
  );
  if (parsedStipend.error) return { error: parsedStipend.error };

  const parsedScalar = parseOptionalReviewNumber(
    annual_ctc_lpa,
    "Annual CTC (LPA)"
  );
  if (parsedScalar.error) return { error: parsedScalar.error };

  const parsedMin = parseOptionalReviewNumber(
    annual_ctc_min_lpa,
    "Annual CTC Min (LPA)"
  );
  if (parsedMin.error) return { error: parsedMin.error };

  const parsedMax = parseOptionalReviewNumber(
    annual_ctc_max_lpa,
    "Annual CTC Max (LPA)"
  );
  if (parsedMax.error) return { error: parsedMax.error };

  const parsedBase = parseOptionalReviewNumber(
    base_salary_lpa,
    "Annual Base Salary (LPA)"
  );
  if (parsedBase.error) return { error: parsedBase.error };

  const stipendNum = parsedStipend.value;
  const ctcScalar = parsedScalar.value;
  const ctcMin = parsedMin.value;
  const ctcMax = parsedMax.value;
  const baseNum = parsedBase.value;

  if ((ctcMin !== null) !== (ctcMax !== null)) {
    return {
      error:
        "Enter both Annual CTC Min (LPA) and Annual CTC Max (LPA) for a salary range, or clear both to save a single Annual CTC.",
    };
  }

  if (ctcMin !== null && ctcMax !== null && ctcMin > ctcMax) {
    return {
      error: "Annual CTC Min (LPA) cannot be greater than Annual CTC Max (LPA).",
    };
  }

  if (
    ctcMin !== null &&
    ctcMax !== null &&
    ctcScalar !== null &&
    ctcScalar !== ctcMin
  ) {
    return {
      error:
        "Annual CTC (LPA) conflicts with Annual CTC Min (LPA). Clear Min and Max to save a single Annual CTC, or keep Annual CTC equal to Min (or blank) for a salary range.",
    };
  }

  let effectiveCtc = ctcScalar;
  let rangeMin = null;
  let rangeMax = null;

  if (ctcMin !== null && ctcMax !== null && ctcMin < ctcMax) {
    effectiveCtc = ctcMin;
    rangeMin = ctcMin;
    rangeMax = ctcMax;
  } else if (ctcMin !== null && ctcMax !== null && ctcMin === ctcMax) {
    effectiveCtc = ctcMin;
    rangeMin = null;
    rangeMax = null;
  }

  const pkgParts = [];
  if (stipendNum !== null) {
    pkgParts.push(`₹${Math.round(stipendNum).toLocaleString()}/month (Stipend)`);
  }
  if (rangeMin !== null && rangeMax !== null) {
    pkgParts.push(`₹${rangeMin}–${rangeMax} LPA (Annual CTC)`);
  } else if (effectiveCtc !== null) {
    pkgParts.push(`₹${effectiveCtc} LPA (Annual CTC)`);
  }
  if (baseNum !== null) {
    pkgParts.push(`₹${baseNum} LPA (Base)`);
  }

  return {
    error: null,
    monthly_stipend_inr: stipendNum,
    annual_ctc_lpa: effectiveCtc,
    annual_ctc_min_lpa: rangeMin,
    annual_ctc_max_lpa: rangeMax,
    base_salary_lpa: baseNum,
    package_summary: pkgParts.length ? pkgParts.join(" | ") : null,
  };
}

export function updateReviewCtcField(prevForm, fieldKey, nextValue) {
  if (fieldKey === "annual_ctc_min_lpa") {
    const prevScalar = String(prevForm?.annual_ctc_lpa ?? "").trim();
    const prevMin = String(prevForm?.annual_ctc_min_lpa ?? "").trim();
    const shouldSyncScalar = prevScalar === "" || prevScalar === prevMin;
    return {
      ...prevForm,
      annual_ctc_min_lpa: nextValue,
      ...(shouldSyncScalar ? { annual_ctc_lpa: nextValue } : {}),
    };
  }
  return {
    ...prevForm,
    [fieldKey]: nextValue,
  };
}
