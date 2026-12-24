function resolveApiBaseUrl() {
  const raw = (import.meta.env?.VITE_API_BASE_URL || "").trim();

  // Explicit relative root ("/") -> same-origin requests (e.g. Vercel /api/* proxy rewrites)
  if (raw === "/") {
    return "";
  }

  const configured = raw.replace(/\/+$/, "");
  const hasWindow = typeof window !== "undefined" && Boolean(window.location?.hostname);
  const host = hasWindow ? window.location.hostname : "";
  const isLoopback = host === "localhost" || host === "127.0.0.1";

  if (!configured) {
    // On deployed non-loopback domains, empty VITE_API_BASE_URL uses same-origin relative URLs
    // so HttpOnly refresh cookies and pp_csrf_token work cleanly across page refreshes.
    if (hasWindow && !isLoopback) {
      return "";
    }
    // Preserve localhost development behavior with same-site loopback pairing
    return host === "localhost" ? "http://localhost:8000" : "http://127.0.0.1:8000";
  }

  // Preserve explicitly configured absolute HTTP(S) or custom relative base URLs;
  // align loopback host pairs during local development so cookies stay same-site.
  if (host === "localhost" && configured.startsWith("http://127.0.0.1:")) {
    return configured.replace("http://127.0.0.1:", "http://localhost:");
  }
  if (host === "127.0.0.1" && configured.startsWith("http://localhost:")) {
    return configured.replace("http://localhost:", "http://127.0.0.1:");
  }
  return configured;
}

const API_BASE_URL = resolveApiBaseUrl();

const DEFAULT_TIMEOUT_MS = 30000;
const REFRESH_TIMEOUT_MS = 12000;

export function isAbortError(err) {
  return Boolean(err && (err.isCallerAbort || err.name === "AbortError"));
}

// Short-lived JWT access token is stored strictly in memory (never in localStorage).
let _accessToken = null;
let _csrfToken = null;
let _onSessionExpired = null;
let _refreshInFlight = null;

function readCookie(name) {
  if (typeof document === "undefined" || !document.cookie) return null;
  const parts = document.cookie.split(";").map((c) => c.trim());
  for (const part of parts) {
    if (part.startsWith(`${name}=`)) {
      return decodeURIComponent(part.slice(name.length + 1));
    }
  }
  return null;
}

export function setAuthSession({ accessToken, csrfToken } = {}) {
  if (accessToken !== undefined) _accessToken = accessToken || null;
  if (csrfToken !== undefined) _csrfToken = csrfToken || null;
}

export function clearAuthSession() {
  _accessToken = null;
  _csrfToken = null;
  if (typeof window !== "undefined" && window.localStorage) {
    try {
      window.localStorage.removeItem("placementpilot_active_conversation_id");
    } catch {
      // ignore storage errors
    }
  }
}

export function setSessionExpiredHandler(handler) {
  _onSessionExpired = typeof handler === "function" ? handler : null;
}

function getEffectiveCsrfToken() {
  return _csrfToken || readCookie("pp_csrf_token");
}

async function performSilentRefresh({ timeoutMs = REFRESH_TIMEOUT_MS } = {}) {
  if (_refreshInFlight) return _refreshInFlight;
  const csrf = getEffectiveCsrfToken();
  const headers = csrf ? { "X-CSRF-Token": csrf } : {};

  _refreshInFlight = (async () => {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const resp = await fetch(`${API_BASE_URL}/api/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers,
        signal: controller.signal,
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.access_token) {
        clearAuthSession();
        return null;
      }
      setAuthSession({
        accessToken: data.access_token,
        csrfToken: data.csrf_token || readCookie("pp_csrf_token"),
      });
      return data;
    } catch {
      return null;
    } finally {
      clearTimeout(timeoutId);
    }
  })().finally(() => {
    _refreshInFlight = null;
  });

  return _refreshInFlight;
}

async function apiRequest(path, options = {}) {
  const {
    timeoutMs = DEFAULT_TIMEOUT_MS,
    signal: externalSignal,
    headers: customHeaders,
    skipAuthRefresh = false,
    includeCsrf = false,
    _retried = false,
    ...fetchOptions
  } = options;
  const controller = new AbortController();
  let timedOut = false;

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      const abortErr = new Error("Request aborted.");
      abortErr.name = "AbortError";
      abortErr.isCallerAbort = true;
      throw abortErr;
    }
    externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }

  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  const requestHeaders = { ...customHeaders };
  if (_accessToken && !requestHeaders.Authorization) {
    requestHeaders.Authorization = `Bearer ${_accessToken}`;
  }
  if (includeCsrf) {
    const csrf = getEffectiveCsrfToken();
    if (csrf) {
      requestHeaders["X-CSRF-Token"] = csrf;
    }
  }
  if (
    fetchOptions.body !== undefined &&
    !(fetchOptions.body instanceof FormData) &&
    !requestHeaders["Content-Type"]
  ) {
    requestHeaders["Content-Type"] = "application/json";
  }

  try {
    const response = await fetch(`${API_BASE_URL}${path}`, {
      ...fetchOptions,
      credentials: "include",
      signal: controller.signal,
      headers: requestHeaders,
    });

    if (
      response.status === 401 &&
      !skipAuthRefresh &&
      !_retried &&
      !path.startsWith("/api/auth/login") &&
      !path.startsWith("/api/auth/refresh") &&
      !path.startsWith("/api/auth/register")
    ) {
      const refreshed = await performSilentRefresh();
      if (refreshed) {
        return apiRequest(path, { ...options, _retried: true });
      }
      if (_onSessionExpired) {
        _onSessionExpired();
      }
    }

    const data = await response.json().catch(() => ({}));

    if (!response.ok) {
      const detail = data.detail;
      let message = "Request failed.";
      if (typeof detail === "string") {
        message = detail;
      } else if (Array.isArray(detail) && detail.length > 0) {
        message = detail
          .map((item) => item?.msg || "Validation error.")
          .join(" ");
      } else if (detail?.message) {
        message = detail.message;
      } else if (data.message) {
        message = data.message;
      }
      const err = new Error(message);
      err.status = response.status;
      err.detail = detail;
      err.code = detail && typeof detail === "object" ? detail.code : undefined;
      throw err;
    }

    return data;
  } catch (err) {
    if (err?.name === "AbortError") {
      if (timedOut) {
        const timeoutErr = new Error("Request timed out while waiting for the backend.");
        timeoutErr.isTimeout = true;
        throw timeoutErr;
      }
      const abortErr = new Error("Request aborted.");
      abortErr.name = "AbortError";
      abortErr.isCallerAbort = true;
      throw abortErr;
    }
    if (
      err instanceof TypeError ||
      /failed to fetch|networkerror|load failed/i.test(String(err?.message || ""))
    ) {
      const networkErr = new Error(
        "Unable to reach the server. Please check your connection and try again."
      );
      networkErr.isNetworkError = true;
      throw networkErr;
    }
    throw err;
  } finally {
    clearTimeout(timeoutId);
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}

export function getApiBaseUrl() {
  if (API_BASE_URL) return API_BASE_URL;
  return typeof window !== "undefined" && window.location?.origin
    ? window.location.origin
    : "";
}

export async function fetchHealth({ signal } = {}) {
  const data = await apiRequest("/health", {
    method: "GET",
    cache: "no-store",
    timeoutMs: 6000,
    signal,
  });
  if (!data || data.status !== "ok") {
    throw new Error("Backend health endpoint returned an unexpected payload.");
  }
  return data;
}

export function runAgentGoal(payload) {
  return apiRequest("/api/agent/run", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchAgentRuns(limit = 50, { signal } = {}) {
  return apiRequest(`/api/agent/runs?limit=${encodeURIComponent(limit)}`, {
    method: "GET",
    signal,
  });
}

export function fetchAgentRunDetail(runId, { signal } = {}) {
  return apiRequest(`/api/agent/runs/${encodeURIComponent(runId)}`, {
    method: "GET",
    signal,
  });
}

export function sendChatMessage(payload) {
  return apiRequest("/api/chat", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 60000,
  });
}

export function listConversations(limit = 25, { signal } = {}) {
  return apiRequest(`/api/chat?limit=${encodeURIComponent(limit)}`, {
    method: "GET",
    signal,
  });
}

export function fetchConversation(conversationId, { signal } = {}) {
  return apiRequest(`/api/chat/${encodeURIComponent(conversationId)}`, {
    method: "GET",
    signal,
  });
}

export function deleteConversation(conversationId) {
  return apiRequest(`/api/chat/${encodeURIComponent(conversationId)}`, {
    method: "DELETE",
  });
}

export function fetchStudentProfile({ signal } = {}) {
  return apiRequest("/api/profile", { method: "GET", signal });
}

export function saveStudentProfile(profile) {
  return apiRequest("/api/profile", {
    method: "PUT",
    body: JSON.stringify(profile),
  });
}

function toQueryString(params = {}) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([key, val]) => {
    if (val !== undefined && val !== null && String(val).trim() !== "") {
      qs.set(key, String(val));
    }
  });
  const str = qs.toString();
  return str ? `?${str}` : "";
}

export function fetchJobSearchHistory(params = {}, { signal } = {}) {
  return apiRequest(`/api/jobs/history${toQueryString(params)}`, {
    method: "GET",
    signal,
  });
}

export function fetchDiscoveredOpportunities(params = {}, { signal } = {}) {
  return apiRequest(`/api/jobs/discovered${toQueryString(params)}`, {
    method: "GET",
    signal,
  });
}

export function fetchUnifiedOpportunities(params = {}, { signal } = {}) {
  return apiRequest(`/api/opportunities/unified${toQueryString(params)}`, {
    method: "GET",
    signal,
  });
}

export function fetchSavedOpportunities(params = {}, { signal } = {}) {
  return apiRequest(`/api/saved-opportunities${toQueryString(params)}`, {
    method: "GET",
    signal,
  });
}

export function createSavedOpportunity(payload) {
  return apiRequest("/api/saved-opportunities", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deleteSavedOpportunity(opportunityId) {
  return apiRequest(
    `/api/saved-opportunities/${encodeURIComponent(opportunityId)}`,
    { method: "DELETE" }
  );
}

export function uploadNoticeFile(file, title = "") {
  const formData = new FormData();
  formData.append("file", file);
  if (title && title.trim()) {
    formData.append("title", title.trim());
  }
  return apiRequest("/api/notices/upload", {
    method: "POST",
    body: formData,
    timeoutMs: 45000,
  });
}

export function uploadNoticeText(payload) {
  return apiRequest("/api/notices/text", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listNotices(params = {}, { signal } = {}) {
  return apiRequest(`/api/notices${toQueryString(params)}`, { method: "GET", signal });
}

export function fetchNoticeDetail(noticeId, { signal } = {}) {
  return apiRequest(`/api/notices/${encodeURIComponent(noticeId)}`, {
    method: "GET",
    signal,
  });
}

export function reviewNotice(noticeId, payload) {
  return apiRequest(`/api/notices/${encodeURIComponent(noticeId)}/review`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function evaluateNotice(noticeId, payload = {}) {
  return apiRequest(`/api/notices/${encodeURIComponent(noticeId)}/evaluate`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function generateNoticeActionPlan(noticeId) {
  return apiRequest(
    `/api/notices/${encodeURIComponent(noticeId)}/action-plan/generate`,
    { method: "POST" }
  );
}

export function fetchActionTasks(params = {}, { signal } = {}) {
  return apiRequest(`/api/tasks${toQueryString(params)}`, { method: "GET", signal });
}

export function createActionTask(payload) {
  return apiRequest("/api/tasks", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateActionTask(taskId, payload) {
  return apiRequest(`/api/tasks/${encodeURIComponent(taskId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteActionTask(taskId) {
  return apiRequest(`/api/tasks/${encodeURIComponent(taskId)}`, {
    method: "DELETE",
  });
}

export function fetchApplicationsWithTimeline(params = {}, { signal } = {}) {
  return apiRequest(`/api/applications${toQueryString(params)}`, {
    method: "GET",
    signal,
  });
}

export function createOrUpdateApplication(payload) {
  return apiRequest("/api/applications", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function appendApplicationEvent(applicationId, payload) {
  return apiRequest(
    `/api/applications/${encodeURIComponent(applicationId)}/events`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

// ---------------------------------------------------------------------------
// Authentication, Institutions, Student Dashboard & Officer Portal APIs
// ---------------------------------------------------------------------------

export function fetchInstitutions({ signal } = {}) {
  return apiRequest("/api/institutions", {
    method: "GET",
    skipAuthRefresh: true,
    signal,
  });
}

export async function registerStudent(payload) {
  // Step 1 creates an unverified account and sends a 6-digit OTP; never sets an auth session
  return apiRequest("/api/auth/register/student", {
    method: "POST",
    body: JSON.stringify(payload),
    skipAuthRefresh: true,
  });
}

export function verifyEmailOtp(payload) {
  return apiRequest("/api/auth/email/verify-otp", {
    method: "POST",
    body: JSON.stringify(payload),
    skipAuthRefresh: true,
  });
}

export function resendEmailOtp(email) {
  return apiRequest("/api/auth/email/resend-otp", {
    method: "POST",
    body: JSON.stringify({ email }),
    skipAuthRefresh: true,
  });
}

export function cancelPendingStudentSignup(pendingSignupToken) {
  return apiRequest("/api/auth/register/cancel-pending", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${pendingSignupToken}`,
    },
    skipAuthRefresh: true,
  });
}

export function completeStudentProfile(payload, onboardingToken) {
  return apiRequest("/api/auth/complete-profile", {
    method: "POST",
    body: JSON.stringify(payload),
    headers: {
      Authorization: `Bearer ${onboardingToken}`,
    },
    skipAuthRefresh: true,
  });
}

export async function acceptOfficerInvitation(payload) {
  const data = await apiRequest("/api/auth/invitations/accept", {
    method: "POST",
    body: JSON.stringify(payload),
    skipAuthRefresh: true,
  });
  setAuthSession({ accessToken: data.access_token, csrfToken: data.csrf_token });
  return data;
}

export async function loginUser(payload) {
  const data = await apiRequest("/api/auth/login", {
    method: "POST",
    body: JSON.stringify(payload),
    skipAuthRefresh: true,
  });
  setAuthSession({ accessToken: data.access_token, csrfToken: data.csrf_token });
  return data;
}

export async function refreshAuthSession(options = {}) {
  return performSilentRefresh(options);
}

export async function logoutUser() {
  try {
    await apiRequest("/api/auth/logout", {
      method: "POST",
      includeCsrf: true,
      skipAuthRefresh: true,
    });
  } finally {
    clearAuthSession();
  }
}

export function fetchCurrentUser({ signal } = {}) {
  return apiRequest("/api/auth/me", { method: "GET", signal });
}

export function changePassword(payload) {
  return apiRequest("/api/auth/password/change", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function forgotPassword(email) {
  return apiRequest("/api/auth/password/forgot", {
    method: "POST",
    body: JSON.stringify({ email }),
    skipAuthRefresh: true,
  });
}

export function verifyPasswordResetOtp(payload) {
  return apiRequest("/api/auth/password/verify-otp", {
    method: "POST",
    body: JSON.stringify(payload),
    skipAuthRefresh: true,
  });
}

export function resetPassword(payload, passwordResetToken = "") {
  const headers = passwordResetToken
    ? { Authorization: `Bearer ${passwordResetToken}` }
    : undefined;
  return apiRequest("/api/auth/password/reset", {
    method: "POST",
    body: JSON.stringify(payload),
    ...(headers ? { headers } : {}),
    skipAuthRefresh: true,
  });
}

export function verifyEmailToken(token) {
  return apiRequest("/api/auth/email/verify", {
    method: "POST",
    body: JSON.stringify({ token }),
    skipAuthRefresh: true,
  });
}

export async function deactivateAccount(password) {
  const res = await apiRequest("/api/auth/account/deactivate", {
    method: "POST",
    body: JSON.stringify({ password }),
  });
  clearAuthSession();
  return res;
}

export function fetchStudentDashboard({ signal } = {}) {
  return apiRequest("/api/students/dashboard", { method: "GET", signal });
}

export function updateStudentProfile(payload) {
  return apiRequest("/api/students/me", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function fetchOfficerDashboard({ signal } = {}) {
  return apiRequest("/api/officer/dashboard", { method: "GET", signal });
}

export function fetchOfficerStudents(params = {}, { signal } = {}) {
  return apiRequest(`/api/officer/students${toQueryString(params)}`, {
    method: "GET",
    signal,
  });
}

export function fetchOfficerStudentDetail(studentUserId, { signal } = {}) {
  return apiRequest(
    `/api/officer/students/${encodeURIComponent(studentUserId)}`,
    { method: "GET", signal }
  );
}

export function fetchOfficerNotices(params = {}, { signal } = {}) {
  return apiRequest(`/api/officer/notices${toQueryString(params)}`, {
    method: "GET",
    signal,
  });
}

export function archiveOfficerNotice(noticeId) {
  return apiRequest(
    `/api/officer/notices/${encodeURIComponent(noticeId)}/archive`,
    { method: "POST" }
  );
}

export function fetchOfficerApplications(params = {}, { signal } = {}) {
  return apiRequest(`/api/officer/applications${toQueryString(params)}`, {
    method: "GET",
    signal,
  });
}

export function createOfficerInvitation(payload) {
  return apiRequest("/api/officer/invitations", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchOfficerInvitations({ signal } = {}) {
  return apiRequest("/api/officer/invitations", { method: "GET", signal });
}

export function revokeOfficerInvitation(invitationId) {
  return apiRequest(
    `/api/officer/invitations/${encodeURIComponent(invitationId)}/revoke`,
    { method: "POST" }
  );
}

export function fetchAnnouncements({ signal } = {}) {
  return apiRequest("/api/announcements", { method: "GET", signal });
}

export function createAnnouncement(payload) {
  return apiRequest("/api/officer/announcements", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
