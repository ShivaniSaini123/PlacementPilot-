import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  parseOptionalReviewNumber,
  resolveReviewCompensation,
  updateReviewCtcField,
} from "../src/utils/noticeReviewHelpers.js";

describe("noticeReviewHelpers", () => {
  it("validates optional non-negative review numbers", () => {
    assert.deepEqual(parseOptionalReviewNumber("", "Annual CTC (LPA)"), {
      value: null,
      error: null,
    });
    assert.deepEqual(parseOptionalReviewNumber("5.5", "Annual CTC (LPA)"), {
      value: 5.5,
      error: null,
    });
    const invalid = parseOptionalReviewNumber("abc", "Annual CTC (LPA)");
    assert.equal(invalid.value, null);
    assert.match(invalid.error, /valid non-negative number/i);

    const neg = parseOptionalReviewNumber("-2", "Annual CTC Min (LPA)");
    assert.equal(neg.value, null);
    assert.match(neg.error, /valid non-negative number/i);
  });

  it("saves valid salary ranges using minimum floor for annual_ctc_lpa", () => {
    const res = resolveReviewCompensation({
      annual_ctc_lpa: "5",
      annual_ctc_min_lpa: "5",
      annual_ctc_max_lpa: "8",
      monthly_stipend_inr: "",
      base_salary_lpa: "",
    });
    assert.equal(res.error, null);
    assert.equal(res.annual_ctc_lpa, 5);
    assert.equal(res.annual_ctc_min_lpa, 5);
    assert.equal(res.annual_ctc_max_lpa, 8);
    assert.equal(res.package_summary, "₹5–8 LPA (Annual CTC)");

    const blankScalar = resolveReviewCompensation({
      annual_ctc_lpa: "",
      annual_ctc_min_lpa: "5.5",
      annual_ctc_max_lpa: "8.5",
    });
    assert.equal(blankScalar.error, null);
    assert.equal(blankScalar.annual_ctc_lpa, 5.5);
    assert.equal(blankScalar.annual_ctc_min_lpa, 5.5);
    assert.equal(blankScalar.annual_ctc_max_lpa, 8.5);
  });

  it("rejects incomplete, inverted, and conflicting CTC edits", () => {
    const onlyMin = resolveReviewCompensation({
      annual_ctc_lpa: "5",
      annual_ctc_min_lpa: "5",
      annual_ctc_max_lpa: "",
    });
    assert.match(onlyMin.error, /both Annual CTC Min/i);

    const onlyMax = resolveReviewCompensation({
      annual_ctc_lpa: "",
      annual_ctc_min_lpa: "",
      annual_ctc_max_lpa: "8",
    });
    assert.match(onlyMax.error, /both Annual CTC Min/i);

    const inverted = resolveReviewCompensation({
      annual_ctc_lpa: "9",
      annual_ctc_min_lpa: "9",
      annual_ctc_max_lpa: "6",
    });
    assert.match(inverted.error, /cannot be greater than/i);

    const conflict = resolveReviewCompensation({
      annual_ctc_lpa: "7",
      annual_ctc_min_lpa: "5",
      annual_ctc_max_lpa: "8",
    });
    assert.match(conflict.error, /conflicts with Annual CTC Min/i);
  });

  it("collapses equal min/max range and supports scalar-only CTC edits", () => {
    const equalRange = resolveReviewCompensation({
      annual_ctc_lpa: "6",
      annual_ctc_min_lpa: "6",
      annual_ctc_max_lpa: "6",
    });
    assert.equal(equalRange.error, null);
    assert.equal(equalRange.annual_ctc_lpa, 6);
    assert.equal(equalRange.annual_ctc_min_lpa, null);
    assert.equal(equalRange.annual_ctc_max_lpa, null);
    assert.equal(equalRange.package_summary, "₹6 LPA (Annual CTC)");

    const scalarOnly = resolveReviewCompensation({
      annual_ctc_lpa: "7.2",
      annual_ctc_min_lpa: "",
      annual_ctc_max_lpa: "",
    });
    assert.equal(scalarOnly.error, null);
    assert.equal(scalarOnly.annual_ctc_lpa, 7.2);
    assert.equal(scalarOnly.annual_ctc_min_lpa, null);
    assert.equal(scalarOnly.annual_ctc_max_lpa, null);
    assert.equal(scalarOnly.package_summary, "₹7.2 LPA (Annual CTC)");
  });

  it("syncs annual_ctc_lpa when editing min if scalar was blank or matched previous min, without silently overwriting divergent scalar edits", () => {
    const synced = updateReviewCtcField(
      { annual_ctc_lpa: "5", annual_ctc_min_lpa: "5", annual_ctc_max_lpa: "8" },
      "annual_ctc_min_lpa",
      "5.5"
    );
    assert.equal(synced.annual_ctc_min_lpa, "5.5");
    assert.equal(synced.annual_ctc_lpa, "5.5");

    const fromBlank = updateReviewCtcField(
      { annual_ctc_lpa: "", annual_ctc_min_lpa: "", annual_ctc_max_lpa: "8" },
      "annual_ctc_min_lpa",
      "5"
    );
    assert.equal(fromBlank.annual_ctc_min_lpa, "5");
    assert.equal(fromBlank.annual_ctc_lpa, "5");

    const divergentKept = updateReviewCtcField(
      { annual_ctc_lpa: "7", annual_ctc_min_lpa: "5", annual_ctc_max_lpa: "8" },
      "annual_ctc_min_lpa",
      "6"
    );
    assert.equal(divergentKept.annual_ctc_min_lpa, "6");
    assert.equal(divergentKept.annual_ctc_lpa, "7");

    const scalarEdited = updateReviewCtcField(
      { annual_ctc_lpa: "5", annual_ctc_min_lpa: "5", annual_ctc_max_lpa: "8" },
      "annual_ctc_lpa",
      "7"
    );
    assert.equal(scalarEdited.annual_ctc_lpa, "7");
    assert.equal(scalarEdited.annual_ctc_min_lpa, "5");
  });
});
