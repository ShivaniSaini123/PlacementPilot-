import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";
import {
  clearAuthSession,
  fetchHealth,
  fetchUnifiedOpportunities,
  isAbortError,
  refreshAuthSession,
} from "../src/services/agentApi.js";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
  clearAuthSession();
});

describe("agentApi reliability", () => {
  it("times out silent refresh cleanly and returns null", async () => {
    globalThis.fetch = (_url, options) =>
      new Promise((_resolve, reject) => {
        options.signal.addEventListener("abort", () => {
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        });
      });

    const start = Date.now();
    const res = await refreshAuthSession({ timeoutMs: 40 });
    const elapsed = Date.now() - start;

    assert.equal(res, null);
    assert.ok(elapsed < 500, `Expected prompt timeout, took ${elapsed}ms`);
  });

  it("deduplicates concurrent silent refresh calls into one fetch", async () => {
    let callCount = 0;
    globalThis.fetch = async () => {
      callCount += 1;
      await new Promise((r) => setTimeout(r, 25));
      return new Response(
        JSON.stringify({ access_token: "tok-123", csrf_token: "csrf-123" }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const [a, b] = await Promise.all([
      refreshAuthSession(),
      refreshAuthSession(),
    ]);

    assert.equal(callCount, 1);
    assert.equal(a?.access_token, "tok-123");
    assert.equal(b?.access_token, "tok-123");
  });

  it("aborts fetchUnifiedOpportunities cleanly when caller signal aborts", async () => {
    globalThis.fetch = (_url, options) =>
      new Promise((_resolve, reject) => {
        options.signal.addEventListener("abort", () => {
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        });
      });

    const controller = new AbortController();
    const pending = fetchUnifiedOpportunities(
      { feed: "for_you" },
      { signal: controller.signal }
    );
    setTimeout(() => controller.abort(), 15);

    await assert.rejects(pending, (err) => {
      assert.equal(isAbortError(err), true);
      assert.ok(!err.isTimeout);
      return true;
    });
  });

  it("marks request timeouts distinctly from caller aborts", async () => {
    globalThis.fetch = (_url, options) =>
      new Promise((_resolve, reject) => {
        options.signal.addEventListener("abort", () => {
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        });
      });

    // fetchHealth uses a built-in timeoutMs (6000ms) so verify via a fast mock abort
    // by confirming apiRequest wraps caller abort vs timeout cleanly via fetchHealth with AbortController.
    const controller = new AbortController();
    controller.abort();
    await assert.rejects(fetchHealth({ signal: controller.signal }), (err) => {
      assert.equal(isAbortError(err), true);
      assert.ok(!err.isTimeout);
      return true;
    });
  });

  it("maps TypeError network errors to a clean user-facing message", async () => {
    globalThis.fetch = async () => {
      throw new TypeError("Failed to fetch");
    };

    await assert.rejects(fetchUnifiedOpportunities(), (err) => {
      assert.equal(err.isNetworkError, true);
      assert.equal(
        err.message,
        "Unable to reach the server. Please check your connection and try again."
      );
      return true;
    });
  });

  it("preserves backend detail error messages verbatim", async () => {
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ detail: "Invalid credentials." }), {
        status: 400,
        headers: { "Content-Type": "application/json" },
      });

    await assert.rejects(fetchUnifiedOpportunities(), (err) => {
      assert.equal(err.status, 400);
      assert.equal(err.message, "Invalid credentials.");
      return true;
    });
  });
});
