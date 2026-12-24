import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, Moon, Sun } from "lucide-react";
import BrandLogo from "./BrandLogo.jsx";
import {
  acceptOfficerInvitation,
  cancelPendingStudentSignup,
  completeStudentProfile,
  fetchCurrentUser,
  fetchInstitutions,
  forgotPassword,
  isAbortError,
  loginUser,
  registerStudent,
  resendEmailOtp,
  resetPassword,
  verifyEmailOtp,
  verifyPasswordResetOtp,
} from "../services/agentApi.js";

const ONBOARDING_STEPS = [
  { id: "register", num: 1, label: "Create Account" },
  { id: "verify_otp", num: 2, label: "Verify Email" },
  { id: "complete_profile", num: 3, label: "Complete Profile" },
  { id: "login", num: 4, label: "Sign In" },
];

const PASSWORD_RESET_STEPS = [
  { num: 1, label: "Request OTP" },
  { num: 2, label: "Verify OTP" },
  { num: 3, label: "New Password" },
];

const DEGREE_SUGGESTIONS = [
  "B.Tech",
  "B.E.",
  "M.Tech",
  "MCA",
  "BCA",
  "B.Sc",
  "M.Sc",
  "MBA",
];

const BRANCH_SUGGESTIONS = [
  "Computer Science and Engineering",
  "Information Technology",
  "Electronics and Communication Engineering",
  "Electrical Engineering",
  "Mechanical Engineering",
  "Civil Engineering",
  "Chemical Engineering",
  "Data Science and AI",
  "Instrumentation Engineering",
];

function formatCountdown(seconds) {
  const safe = Math.max(0, Math.floor(seconds || 0));
  const m = Math.floor(safe / 60);
  const s = safe % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function PasswordInput({
  id,
  label,
  value,
  onChange,
  placeholder,
  autoComplete,
  helperText,
}) {
  const [visible, setVisible] = useState(false);
  return (
    <div>
      <label
        htmlFor={id}
        className="mb-1.5 block text-xs font-semibold text-slate-300"
      >
        {label}
      </label>
      <div className="relative">
        <input
          id={id}
          type={visible ? "text" : "password"}
          value={value}
          onChange={onChange}
          placeholder={placeholder}
          autoComplete={autoComplete}
          required
          className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 pr-16 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
        />
        <button
          type="button"
          aria-label={visible ? "Hide password" : "Show password"}
          onClick={() => setVisible((v) => !v)}
          className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded-lg px-2 py-1 text-[11px] font-semibold text-slate-400 hover:text-white"
        >
          {visible ? "Hide" : "Show"}
        </button>
      </div>
      {helperText && (
        <p className="mt-1 text-[11px] text-slate-400">{helperText}</p>
      )}
    </div>
  );
}

function OnboardingStepper({ currentMode }) {
  const activeIdx = ONBOARDING_STEPS.findIndex((s) => s.id === currentMode);
  if (activeIdx === -1) return null;

  return (
    <div
      aria-label="Registration progress"
      className="mt-5 grid grid-cols-4 gap-1.5"
    >
      {ONBOARDING_STEPS.map((step, idx) => {
        const isCurrent = idx === activeIdx;
        const isCompleted = idx < activeIdx && currentMode !== "login";
        return (
          <div
            key={step.id}
            className={`rounded-xl border px-2 py-2 text-center transition ${
              isCurrent
                ? "border-indigo-500 bg-indigo-500/15 text-white"
                : isCompleted
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-slate-800 bg-[#0a1221] text-slate-500"
            }`}
          >
            <div className="text-[10px] font-extrabold uppercase tracking-wider">
              Step {step.num}
            </div>
            <div className="mt-0.5 truncate text-[11px] font-semibold">
              {step.label}
            </div>
          </div>
        );
      })}
    </div>
  );
}

export default function AuthScreens({
  onAuthenticated,
  sessionMessage = "",
  initialMode = "login",
  onNavigate = null,
  isDark = false,
  onToggleTheme = null,
}) {
  // Modes: login | register | verify_otp | complete_profile | invite | forgot
  const [mode, setMode] = useState(
    initialMode === "officer_demo" ? "login" : initialMode || "login"
  );
  const [demoOfficerContext, setDemoOfficerContext] = useState(
    initialMode === "officer_demo"
  );
  const [institutions, setInstitutions] = useState([]);
  const [institutionsLoading, setInstitutionsLoading] = useState(false);
  const [institutionsError, setInstitutionsError] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(sessionMessage || "");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (
      initialMode &&
      ["login", "officer_demo", "register", "invite", "forgot"].includes(initialMode) &&
      mode !== "verify_otp" &&
      mode !== "complete_profile"
    ) {
      if (initialMode === "officer_demo") {
        setMode("login");
        setDemoOfficerContext(true);
        setLoginInstCode("PP-DEMO");
      } else {
        setMode(initialMode);
        setDemoOfficerContext(false);
      }
    }
  }, [initialMode]);

  useEffect(() => {
    if (sessionMessage) {
      setError(sessionMessage);
    }
  }, [sessionMessage]);

  // Step 4 — Login state (no credentials are ever hardcoded in frontend code)
  const [loginEmail, setLoginEmail] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginInstCode, setLoginInstCode] = useState(
    initialMode === "officer_demo" ? "PP-DEMO" : ""
  );
  const [pendingUnverifiedEmail, setPendingUnverifiedEmail] = useState("");
  const [pendingLoginRecovery, setPendingLoginRecovery] = useState(null);

  // Step 1 — Lightweight Student Signup state
  const [regName, setRegName] = useState("");
  const [regEmail, setRegEmail] = useState("");
  const [regPassword, setRegPassword] = useState("");
  const [regConfirmPassword, setRegConfirmPassword] = useState("");
  const [regInstCode, setRegInstCode] = useState("");

  // Step 2 — Email OTP Verification state (OTP is delivered strictly via email, never rendered in UI)
  const [otpEmail, setOtpEmail] = useState("");
  const [otpCode, setOtpCode] = useState("");
  const [otpSecondsLeft, setOtpSecondsLeft] = useState(0);
  const [otpExpired, setOtpExpired] = useState(false);
  const [resendCooldown, setResendCooldown] = useState(0);
  const [pendingSignupToken, setPendingSignupToken] = useState("");
  const [showCancelConfirm, setShowCancelConfirm] = useState(false);
  const [cancelLoading, setCancelLoading] = useState(false);
  const [resendLoading, setResendLoading] = useState(false);

  // Step 3 — Complete Student Profile state (strictly scoped onboarding token in memory)
  const [onboardingToken, setOnboardingToken] = useState("");
  const [onboardingInstitution, setOnboardingInstitution] = useState(null);
  const [profName, setProfName] = useState("");
  const [profDegree, setProfDegree] = useState("B.Tech");
  const [profBranch, setProfBranch] = useState("");
  const [profGradYear, setProfGradYear] = useState("2027");
  const [profCgpa, setProfCgpa] = useState("");
  const [profBacklogs, setProfBacklogs] = useState("0");
  const [profPhone, setProfPhone] = useState("");
  const [profEnrollment, setProfEnrollment] = useState("");

  // Officer invitation state
  const [invToken, setInvToken] = useState("");
  const [invName, setInvName] = useState("");
  const [invPassword, setInvPassword] = useState("");
  const [inviteErrorShowSignIn, setInviteErrorShowSignIn] = useState(false);

  // Forgot & OTP-based reset password state (shared for Students & Placement Officers)
  const [resetStep, setResetStep] = useState(1);
  const [forgotEmail, setForgotEmail] = useState("");
  const [resetOtpCode, setResetOtpCode] = useState("");
  const [resetOtpSecondsLeft, setResetOtpSecondsLeft] = useState(0);
  const [resetOtpExpired, setResetOtpExpired] = useState(false);
  const [resetResendCooldown, setResetResendCooldown] = useState(0);
  const [resetResendLoading, setResetResendLoading] = useState(false);
  const [passwordResetToken, setPasswordResetToken] = useState("");
  const [resetNewPass, setResetNewPass] = useState("");
  const [resetConfirmPass, setResetConfirmPass] = useState("");

  const loadInstitutions = useCallback(async ({ signal } = {}) => {
    setInstitutionsLoading(true);
    setInstitutionsError("");
    try {
      const res = await fetchInstitutions({ signal });
      if (signal?.aborted) return;
      const list = Array.isArray(res?.items) ? res.items : [];
      setInstitutions(list);
      if (list.length > 0) {
        setRegInstCode((prev) => prev || list[0].institution_code);
      }
    } catch (err) {
      if (isAbortError(err)) return;
      setInstitutions([]);
      setInstitutionsError("Could not load institution list. You can retry or enter your code.");
    } finally {
      if (!signal?.aborted) setInstitutionsLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadInstitutions({ signal: controller.signal });
    return () => controller.abort();
  }, [loadInstitutions]);

  useEffect(() => {
    if (!showCancelConfirm) return undefined;
    const onKeyDown = (event) => {
      if (event.key === "Escape" && !cancelLoading) {
        setShowCancelConfirm(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [showCancelConfirm, cancelLoading]);

  // Countdown timers for OTP expiry & resend cooldown
  useEffect(() => {
    if (otpSecondsLeft <= 0 && resendCooldown <= 0) return undefined;
    const timer = setInterval(() => {
      setOtpSecondsLeft((s) => {
        if (s <= 1) {
          if (s === 1) setOtpExpired(true);
          return 0;
        }
        return s - 1;
      });
      setResendCooldown((c) => (c > 0 ? c - 1 : 0));
    }, 1000);
    return () => clearInterval(timer);
  }, [otpSecondsLeft > 0, resendCooldown > 0]);

  // Countdown timers for password-reset OTP expiry & resend cooldown
  useEffect(() => {
    if (resetOtpSecondsLeft <= 0 && resetResendCooldown <= 0) return undefined;
    const timer = setInterval(() => {
      setResetOtpSecondsLeft((s) => {
        if (s <= 1) {
          if (s === 1) setResetOtpExpired(true);
          return 0;
        }
        return s - 1;
      });
      setResetResendCooldown((c) => (c > 0 ? c - 1 : 0));
    }, 1000);
    return () => clearInterval(timer);
  }, [resetOtpSecondsLeft > 0, resetResendCooldown > 0]);

  const switchMode = (next) => {
    const isDemo = next === "officer_demo";
    setMode(isDemo ? "login" : next);
    setDemoOfficerContext(isDemo);
    if (isDemo) {
      setLoginInstCode("PP-DEMO");
    } else if (next === "login") {
      setLoginInstCode((prev) => (prev === "PP-DEMO" ? "" : prev));
    }
    setError("");
    setNotice("");
    setPendingUnverifiedEmail("");
    setPendingLoginRecovery(null);
    setShowCancelConfirm(false);
    setInviteErrorShowSignIn(false);
    if (next !== "forgot") {
      setResetStep(1);
      setResetOtpCode("");
      setResetOtpSecondsLeft(0);
      setResetOtpExpired(false);
      setResetResendCooldown(0);
      setPasswordResetToken("");
      setResetNewPass("");
      setResetConfirmPass("");
    }
    if (onNavigate) {
      const routeMap = {
        login: "/login",
        officer_demo: "/officer-demo",
        register: "/signup",
        invite: "/officer-invite",
        forgot: "/forgot-password",
      };
      if (routeMap[next]) {
        onNavigate(routeMap[next]);
      }
    }
  };

  // -------------------------------------------------------------------------
  // Step 1: Student Signup -> Redirect to Step 2 Email OTP Verification
  // -------------------------------------------------------------------------
  async function handleStudentSignup(e) {
    e.preventDefault();
    setError("");
    setNotice("");

    if (regName.trim().length < 2) {
      setError("Please enter your full name.");
      return;
    }
    if (regPassword.length < 8) {
      setError("Password must be at least 8 characters long.");
      return;
    }
    if (regPassword !== regConfirmPassword) {
      setError("Password and confirm password do not match.");
      return;
    }
    if (!regInstCode.trim()) {
      setError("Please select or enter a valid institution code.");
      return;
    }

    setLoading(true);
    try {
      const res = await registerStudent({
        full_name: regName.trim(),
        email: regEmail.trim(),
        password: regPassword,
        confirm_password: regConfirmPassword,
        institution_code: regInstCode.trim(),
      });
      setOtpEmail(res.email || regEmail.trim().toLowerCase());
      setProfName(res.full_name || regName.trim());
      setOnboardingInstitution(res.institution || null);
      setPendingSignupToken(res.pending_signup_token || "");
      setShowCancelConfirm(false);
      setOtpCode("");
      setOtpSecondsLeft(res.otp_expires_in_seconds || 300);
      setOtpExpired(false);
      setResendCooldown(res.resend_cooldown_seconds || 60);
      setNotice(
        res.message ||
          `We sent a 6-digit verification code to ${res.email || regEmail.trim().toLowerCase()}. Please check your email inbox.`
      );
      setMode("verify_otp");
    } catch (err) {
      setError(err.message || "Could not create your account.");
    } finally {
      setLoading(false);
    }
  }

  // -------------------------------------------------------------------------
  // Step 2: Verify 6-digit OTP -> Redirect to Step 3 Complete Student Profile
  // -------------------------------------------------------------------------
  async function handleVerifyOtp(e) {
    e.preventDefault();
    setError("");
    setNotice("");

    const cleanOtp = otpCode.replace(/\D/g, "");
    if (cleanOtp.length !== 6) {
      setError("Please enter the 6-digit numeric verification code.");
      return;
    }

    setLoading(true);
    try {
      const res = await verifyEmailOtp({
        email: otpEmail.trim(),
        otp: cleanOtp,
      });
      setOtpCode("");
      setOtpExpired(false);
      setPendingSignupToken("");
      setShowCancelConfirm(false);
      if (res.next_step === "complete_profile" && res.onboarding_token) {
        setOnboardingToken(res.onboarding_token);
        setProfName(res.full_name || profName);
        if (res.institution) setOnboardingInstitution(res.institution);
        setNotice(res.message || "Email verified! Now complete your academic profile.");
        setMode("complete_profile");
      } else {
        setLoginEmail(res.email || otpEmail);
        setNotice(res.message || "Email verified! Please sign in.");
        setMode("login");
      }
    } catch (err) {
      if (err.code === "OTP_EXPIRED") {
        setOtpSecondsLeft(0);
        setOtpExpired(true);
        setError("");
      } else {
        setError(err.message || "OTP verification failed.");
      }
    } finally {
      setLoading(false);
    }
  }

  async function handleResendOtp() {
    if (!otpEmail || resendCooldown > 0 || loading || resendLoading || cancelLoading) return;
    setError("");
    setNotice("");
    setResendLoading(true);
    try {
      const res = await resendEmailOtp(otpEmail.trim());
      setOtpSecondsLeft(res.otp_expires_in_seconds || 300);
      setOtpExpired(false);
      setOtpCode("");
      setResendCooldown(res.resend_cooldown_seconds || 60);
      setShowCancelConfirm(false);
      setNotice(
        res.message || `A new 6-digit verification code has been sent to ${otpEmail}.`
      );
    } catch (err) {
      setError(err.message || "We couldn't send your verification email. Please try again.");
    } finally {
      setResendLoading(false);
    }
  }

  async function handleConfirmCancelPendingSignup() {
    if (cancelLoading || loading || resendLoading) return;
    if (!pendingSignupToken) {
      setShowCancelConfirm(false);
      setError(
        "Your signup cancellation session is unavailable or expired. Please sign in with your email and password to resume verification or cancel this pending signup."
      );
      return;
    }
    setError("");
    setNotice("");
    setCancelLoading(true);
    try {
      const res = await cancelPendingStudentSignup(pendingSignupToken);
      setPendingSignupToken("");
      setOtpEmail("");
      setOtpCode("");
      setOtpSecondsLeft(0);
      setOtpExpired(false);
      setResendCooldown(0);
      setShowCancelConfirm(false);
      setRegPassword("");
      setRegConfirmPassword("");
      setLoginPassword("");
      setNotice(
        res.message ||
          "Your pending signup has been cancelled and deleted. You can sign up again anytime."
      );
      setMode("register");
    } catch (err) {
      setShowCancelConfirm(false);
      setError(err.message || "Could not cancel your pending signup. Please try again.");
    } finally {
      setCancelLoading(false);
    }
  }

  // -------------------------------------------------------------------------
  // Step 3: Complete Student Profile -> Redirect to Step 4 Login (NO auto-dashboard)
  // -------------------------------------------------------------------------
  async function handleCompleteProfile(e) {
    e.preventDefault();
    setError("");
    setNotice("");

    const parsedYear = Number(profGradYear);
    const parsedCgpa = Number(profCgpa);
    const parsedBacklogs = Number(profBacklogs || "0");

    if (!profDegree.trim() || !profBranch.trim()) {
      setError("Degree and branch/department are required.");
      return;
    }
    if (!Number.isInteger(parsedYear) || parsedYear < 2020 || parsedYear > 2035) {
      setError("Graduation year must be between 2020 and 2035.");
      return;
    }
    if (profCgpa === "" || Number.isNaN(parsedCgpa) || parsedCgpa < 0 || parsedCgpa > 10) {
      setError("Please enter a valid CGPA between 0.0 and 10.0.");
      return;
    }
    if (!Number.isInteger(parsedBacklogs) || parsedBacklogs < 0 || parsedBacklogs > 50) {
      setError("Active backlogs must be a non-negative integer.");
      return;
    }

    setLoading(true);
    try {
      const res = await completeStudentProfile(
        {
          full_name: profName.trim(),
          degree: profDegree.trim(),
          branch: profBranch.trim(),
          graduation_year: parsedYear,
          cgpa: parsedCgpa,
          active_backlogs: parsedBacklogs,
          phone_number: profPhone.trim() || null,
          enrollment_number: profEnrollment.trim() || null,
        },
        onboardingToken
      );
      // Clear onboarding token and redirect explicitly to Login page (never auto-dashboard)
      setOnboardingToken("");
      setLoginEmail(res.email || otpEmail || loginEmail);
      setLoginPassword("");
      setNotice(
        res.message ||
          "Profile completed successfully! Please sign in with your email and password."
      );
      setMode("login");
    } catch (err) {
      setError(err.message || "Could not save your student profile.");
    } finally {
      setLoading(false);
    }
  }

  // -------------------------------------------------------------------------
  // Step 4: Login -> Verify identity via /api/auth/me -> Role-based Dashboard
  // -------------------------------------------------------------------------
  async function handleLogin(e) {
    e.preventDefault();
    setLoading(true);
    setError("");
    setNotice("");
    setPendingUnverifiedEmail("");

    try {
      const loginData = await loginUser({
        email: loginEmail.trim(),
        password: loginPassword,
        ...(loginInstCode.trim() ? { institution_code: loginInstCode.trim() } : {}),
      });
      // Confirm authenticated identity & role strictly from /api/auth/me
      const verifiedMe = await fetchCurrentUser().catch(() => loginData);
      onAuthenticated({ ...loginData, ...verifiedMe });
    } catch (err) {
      if (err.code === "EMAIL_NOT_VERIFIED") {
        const targetEmail = err.detail?.email || loginEmail.trim().toLowerCase();
        setPendingUnverifiedEmail(targetEmail);
        setPendingLoginRecovery(err.detail || { email: targetEmail });
        setError(err.message || "Please verify your email address before signing in.");
      } else if (err.code === "PROFILE_INCOMPLETE" && err.detail?.onboarding_token) {
        setOnboardingToken(err.detail.onboarding_token);
        setProfName(err.detail.full_name || "");
        setOnboardingInstitution(err.detail.institution || null);
        setOtpEmail(err.detail.email || loginEmail.trim().toLowerCase());
        setNotice("Your email is verified. Complete your student profile to finish setup.");
        setMode("complete_profile");
      } else {
        setError(err.message || "Sign in failed.");
      }
    } finally {
      setLoading(false);
    }
  }

  function jumpToVerifyPendingEmail() {
    const recovery = pendingLoginRecovery || {};
    const target = recovery.email || pendingUnverifiedEmail || loginEmail.trim().toLowerCase();
    const secsLeft =
      typeof recovery.otp_seconds_remaining === "number"
        ? Math.max(0, recovery.otp_seconds_remaining)
        : 0;
    const cdLeft =
      typeof recovery.resend_cooldown_seconds === "number"
        ? Math.max(0, recovery.resend_cooldown_seconds)
        : 0;

    setOtpEmail(target);
    setOtpCode("");
    setPendingSignupToken(recovery.pending_signup_token || "");
    setOtpSecondsLeft(secsLeft);
    setOtpExpired(secsLeft === 0);
    setResendCooldown(cdLeft);
    setPendingUnverifiedEmail("");
    setPendingLoginRecovery(null);
    setShowCancelConfirm(false);
    setError("");
    setNotice(
      secsLeft > 0
        ? `Enter the 6-digit verification code sent to ${target}, or request a new OTP.`
        : ""
    );
    setMode("verify_otp");
  }

  // -------------------------------------------------------------------------
  // Officer Invitation & Password Reset
  // -------------------------------------------------------------------------
  async function handleAcceptInvite(e) {
    e.preventDefault();
    setLoading(true);
    setError("");
    setNotice("");
    setInviteErrorShowSignIn(false);
    try {
      const data = await acceptOfficerInvitation({
        invitation_token: invToken.trim(),
        full_name: invName.trim(),
        password: invPassword,
      });
      const verifiedMe = await fetchCurrentUser().catch(() => data);
      onAuthenticated({ ...data, ...verifiedMe });
    } catch (err) {
      const rawMsg = err.message || "";
      const isTokenReuseOrLifecycle =
        err.status === 400 ||
        err.status === 409 ||
        /expired|revoked|accepted|already|used|invalid/i.test(rawMsg);
      setInviteErrorShowSignIn(isTokenReuseOrLifecycle);
      setError(
        rawMsg ||
          "This officer invitation token is invalid, expired, revoked, or has already been accepted and cannot be reused."
      );
    } finally {
      setLoading(false);
    }
  }

  async function handleForgot(e) {
    e.preventDefault();
    const cleanedEmail = forgotEmail.trim();
    if (!cleanedEmail) {
      setError("Please enter your registered email address.");
      return;
    }
    setLoading(true);
    setError("");
    setNotice("");
    try {
      const res = await forgotPassword(cleanedEmail);
      setResetOtpCode("");
      setPasswordResetToken("");
      setResetNewPass("");
      setResetConfirmPass("");
      setResetOtpSecondsLeft(res.otp_expires_in_seconds || 300);
      setResetOtpExpired(false);
      setResetResendCooldown(res.resend_cooldown_seconds || 60);
      setResetStep(2);
      setNotice(
        res.message ||
          "If an active account matches that email address, a 6-digit password reset code has been sent."
      );
    } catch (err) {
      setError(err.message || "Could not send password reset OTP.");
    } finally {
      setLoading(false);
    }
  }

  async function handleResendResetOtp() {
    if (!forgotEmail.trim() || resetResendCooldown > 0 || loading || resetResendLoading) return;
    setError("");
    setNotice("");
    setResetResendLoading(true);
    try {
      const res = await forgotPassword(forgotEmail.trim());
      setResetOtpCode("");
      setResetOtpSecondsLeft(res.otp_expires_in_seconds || 300);
      setResetOtpExpired(false);
      setResetResendCooldown(res.resend_cooldown_seconds || 60);
      setNotice(
        res.message ||
          "If an active account matches that email address, a new 6-digit password reset code has been sent."
      );
    } catch (err) {
      setError(err.message || "Could not resend password reset OTP.");
    } finally {
      setResetResendLoading(false);
    }
  }

  async function handleVerifyResetOtp(e) {
    e.preventDefault();
    setError("");
    setNotice("");
    const cleanOtp = resetOtpCode.replace(/\D/g, "");
    if (cleanOtp.length !== 6) {
      setError("Please enter the 6-digit numeric verification code.");
      return;
    }
    setLoading(true);
    try {
      const res = await verifyPasswordResetOtp({
        email: forgotEmail.trim(),
        otp: cleanOtp,
      });
      setPasswordResetToken(res.password_reset_token || "");
      setResetOtpCode("");
      setResetOtpExpired(false);
      setResetStep(3);
      setNotice(
        res.message || "Verification code confirmed. You may now set a new password."
      );
    } catch (err) {
      if (err.code === "OTP_EXPIRED") {
        setResetOtpSecondsLeft(0);
        setResetOtpExpired(true);
      }
      setError(err.message || "Verification code could not be verified.");
    } finally {
      setLoading(false);
    }
  }

  async function handleReset(e) {
    e.preventDefault();
    setError("");
    setNotice("");
    if (resetNewPass.length < 8) {
      setError("Password must be at least 8 characters long.");
      return;
    }
    if (resetNewPass !== resetConfirmPass) {
      setError("New password and confirm password do not match.");
      return;
    }
    if (!passwordResetToken) {
      setError("Your password reset verification session is missing or expired. Please verify a new OTP.");
      setResetStep(1);
      return;
    }
    setLoading(true);
    try {
      const res = await resetPassword(
        {
          new_password: resetNewPass,
          confirm_password: resetConfirmPass,
        },
        passwordResetToken
      );
      const targetEmail = forgotEmail.trim();
      setLoginEmail(targetEmail);
      setLoginPassword("");
      switchMode("login");
      setNotice(
        res.message || "Your password has been updated. Please sign in with your new password."
      );
    } catch (err) {
      setError(err.message || "Password reset failed.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-gradient-to-b from-indigo-50/70 via-slate-50 to-slate-100 px-4 py-10 text-slate-900 dark:from-slate-950 dark:via-[#080d1a] dark:to-[#080d1a] dark:text-slate-100">
      <div className="mb-4 flex w-full max-w-xl items-center justify-between">
        {onNavigate ? (
          <button
            type="button"
            onClick={() => onNavigate("/")}
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 shadow-xs transition hover:border-indigo-300 hover:text-indigo-600 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300 dark:hover:text-white"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Back to Home
          </button>
        ) : (
          <span />
        )}
        {onToggleTheme && (
          <button
            type="button"
            onClick={onToggleTheme}
            aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
            className="rounded-xl border border-slate-200 bg-white p-2 text-slate-600 shadow-xs transition hover:bg-slate-100 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300"
          >
            {isDark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </button>
        )}
      </div>

      <div className="w-full max-w-xl rounded-2xl border border-slate-800 bg-[#0d1628] p-6 text-slate-100 shadow-2xl shadow-indigo-950/20 sm:p-8">
        {/* Branding Header */}
        <div className="flex items-center justify-between gap-3">
          <BrandLogo
            dark
            size="lg"
            subtitle="AI-Powered Multi-Institution Campus Placement Platform"
            onClick={onNavigate ? () => onNavigate("/") : null}
          />
        </div>

        {/* Top Auth Navigation */}
        <div className="mt-6 flex flex-wrap gap-1.5 rounded-xl border border-slate-800 bg-[#0a1221] p-1">
          {[
            ["login", "Sign In"],
            ["register", "Student Sign Up"],
            ["invite", "Officer Activation"],
            ["forgot", "Forgot Password"],
          ].map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => switchMode(id)}
              className={`flex-1 rounded-lg px-2.5 py-1.5 text-xs font-bold transition ${
                mode === id ||
                (id === "register" && (mode === "verify_otp" || mode === "complete_profile"))
                  ? "bg-indigo-500 text-white"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {/* 4-Step Progress Bar for Student Registration & Login */}
        {(mode === "register" ||
          mode === "verify_otp" ||
          mode === "complete_profile") && <OnboardingStepper currentMode={mode} />}

        {/* Feedback Banners */}
        {error && (
          <div
            role="alert"
            className="mt-4 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-200"
          >
            <p>{error}</p>
            {pendingUnverifiedEmail && (
              <button
                type="button"
                onClick={jumpToVerifyPendingEmail}
                className="mt-2 rounded-lg bg-red-500/25 px-3 py-1.5 text-[11px] font-bold text-white hover:bg-red-500/40"
              >
                Verify {pendingUnverifiedEmail} with OTP →
              </button>
            )}
            {mode === "invite" && inviteErrorShowSignIn && (
              <div className="mt-2.5 flex flex-wrap items-center gap-2 border-t border-red-500/25 pt-2.5">
                <span className="text-[11px] text-red-100/90">
                  One-time invitations cannot be reused. Already activated your officer account?
                </span>
                <a
                  href="/login"
                  onClick={(e) => {
                    e.preventDefault();
                    switchMode("login");
                  }}
                  className="inline-flex items-center rounded-lg bg-indigo-500 px-3 py-1.5 text-[11px] font-bold text-white transition hover:bg-indigo-400"
                >
                  Sign In at /login →
                </a>
              </div>
            )}
          </div>
        )}
        {notice && (
          <div className="mt-4 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200 break-words">
            {notice}
          </div>
        )}

        {/* STEP 1 — STUDENT SIGNUP */}
        {mode === "register" && (
          <form onSubmit={handleStudentSignup} className="mt-5 space-y-4">
            <p className="text-xs text-slate-400">
              Create your student account in 3 quick steps: account details, 6-digit email OTP verification, and academic profile. Placement Officers join via institution invitation only.
            </p>

            <div>
              <label
                htmlFor="reg-name"
                className="mb-1.5 block text-xs font-semibold text-slate-300"
              >
                Full Name
              </label>
              <input
                id="reg-name"
                type="text"
                value={regName}
                onChange={(e) => setRegName(e.target.value)}
                required
                placeholder="Aarav Sharma"
                autoComplete="name"
                className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div>
              <label
                htmlFor="reg-email"
                className="mb-1.5 block text-xs font-semibold text-slate-300"
              >
                Email Address
              </label>
              <input
                id="reg-email"
                type="email"
                value={regEmail}
                onChange={(e) => setRegEmail(e.target.value)}
                required
                placeholder="aarav@campus.edu"
                autoComplete="email"
                className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div>
              <label
                htmlFor="reg-inst"
                className="mb-1.5 block text-xs font-semibold text-slate-300"
              >
                Institution
              </label>
              {institutions.length > 0 ? (
                <select
                  id="reg-inst"
                  value={regInstCode}
                  onChange={(e) => setRegInstCode(e.target.value)}
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-sm text-white focus:border-indigo-500 focus:outline-none"
                >
                  {institutions.map((inst) => (
                    <option key={inst.institution_code} value={inst.institution_code}>
                      {inst.institution_name} ({inst.institution_code})
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  id="reg-inst"
                  type="text"
                  value={regInstCode}
                  onChange={(e) => setRegInstCode(e.target.value)}
                  required
                  placeholder={
                    institutionsLoading
                      ? "Loading institutions..."
                      : "Enter institution code (e.g. PP-DEMO)"
                  }
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
              )}
              {institutionsError && (
                <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-amber-300">
                  <span>{institutionsError}</span>
                  <button
                    type="button"
                    disabled={institutionsLoading}
                    onClick={() => loadInstitutions()}
                    className="shrink-0 font-bold underline hover:text-amber-200 disabled:opacity-50"
                  >
                    {institutionsLoading ? "Retrying..." : "Retry"}
                  </button>
                </div>
              )}
            </div>

            <PasswordInput
              id="reg-password"
              label="Password"
              value={regPassword}
              onChange={(e) => setRegPassword(e.target.value)}
              placeholder="Create a strong password"
              autoComplete="new-password"
              helperText="At least 8 characters including uppercase, lowercase, a number, and a symbol."
            />

            <PasswordInput
              id="reg-confirm-password"
              label="Confirm Password"
              value={regConfirmPassword}
              onChange={(e) => setRegConfirmPassword(e.target.value)}
              placeholder="Re-enter your password"
              autoComplete="new-password"
            />

            <button
              type="submit"
              disabled={loading}
              className="w-full rounded-xl bg-indigo-500 px-4 py-2.5 text-sm font-bold text-white transition hover:bg-indigo-400 disabled:opacity-50"
            >
              {loading ? "Creating account & sending OTP..." : "Continue to Email Verification →"}
            </button>
          </form>
        )}

        {/* STEP 2 — EMAIL OTP VERIFICATION */}
        {mode === "verify_otp" && (
          <div className="mt-5 space-y-4">
            <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4">
              <p className="text-xs font-semibold text-slate-300">
                Verification code sent to
              </p>
              <p className="mt-1 text-sm font-bold text-white">{otpEmail}</p>
              <p className="mt-1.5 text-xs text-slate-400">
                Check your email inbox (and spam folder) and enter the 6-digit verification code below.
              </p>
              <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                {otpSecondsLeft > 0 && !otpExpired ? (
                  <span className="font-medium text-slate-300">
                    Code expires in{" "}
                    <span className="font-mono font-bold text-indigo-300">
                      {formatCountdown(otpSecondsLeft)}
                    </span>
                  </span>
                ) : (
                  <span className="font-semibold text-amber-300">
                    Your verification code has expired.
                  </span>
                )}
                {resendCooldown > 0 && (
                  <span className="text-slate-400">
                    Resend available in {resendCooldown}s
                  </span>
                )}
              </div>
            </div>

            {/* Dedicated Expired OTP Recovery Panel (keeps user on verification screen with both actions) */}
            {(otpExpired || otpSecondsLeft === 0) && (
              <div
                role="status"
                className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-100"
              >
                <p className="font-bold text-amber-200">
                  Your verification code has expired.
                </p>
                <p className="mt-1 text-amber-100/90">
                  Request a new 6-digit verification code to continue, or cancel this pending signup and delete your unverified account.
                </p>
              </div>
            )}

            <form onSubmit={handleVerifyOtp} className="space-y-4">
              <div>
                <label
                  htmlFor="otp-input"
                  className="mb-1.5 block text-xs font-semibold text-slate-300"
                >
                  6-Digit Email Verification Code
                </label>
                <input
                  id="otp-input"
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={6}
                  value={otpCode}
                  onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                  placeholder="000000"
                  required
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-4 py-3 text-center font-mono text-2xl font-bold tracking-[0.4em] text-white placeholder-slate-600 focus:border-indigo-500 focus:outline-none"
                />
              </div>

              <button
                type="submit"
                disabled={loading || resendLoading || cancelLoading || otpCode.length !== 6}
                className="w-full rounded-xl bg-indigo-500 px-4 py-2.5 text-sm font-bold text-white transition hover:bg-indigo-400 disabled:opacity-50"
              >
                {loading ? "Verifying OTP..." : "Verify Email & Continue →"}
              </button>
            </form>

            {/* Always-available Recovery Actions: Resend OTP & Cancel Signup / Delete Pending Account */}
            <div className="space-y-2.5 rounded-xl border border-slate-800 bg-[#0a1221] p-3.5">
              <div className="flex flex-col gap-2 sm:flex-row">
                <button
                  type="button"
                  disabled={resendCooldown > 0 || loading || resendLoading || cancelLoading}
                  onClick={handleResendOtp}
                  className="flex-1 rounded-xl border border-indigo-500/40 bg-indigo-500/15 px-3.5 py-2 text-xs font-bold text-indigo-200 transition hover:bg-indigo-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {resendLoading
                    ? "Sending new OTP..."
                    : resendCooldown > 0
                    ? `Resend OTP in ${resendCooldown}s`
                    : "Resend OTP"}
                </button>
                <button
                  type="button"
                  disabled={loading || resendLoading || cancelLoading}
                  onClick={() => {
                    setError("");
                    setShowCancelConfirm(true);
                  }}
                  className="flex-1 rounded-xl border border-red-500/35 bg-red-500/10 px-3.5 py-2 text-xs font-bold text-red-200 transition hover:bg-red-500/20 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  Cancel signup / Delete pending account
                </button>
              </div>

              {/* Confirmation Dialog before deleting pending unverified account */}
              {showCancelConfirm && (
                <div
                  role="dialog"
                  aria-modal="false"
                  aria-label="Confirm pending signup cancellation"
                  className="mt-2 rounded-xl border border-red-500/40 bg-red-950/40 p-3.5 text-xs text-red-100"
                >
                  <p className="font-bold text-red-200">
                    Delete pending signup for {otpEmail}?
                  </p>
                  <p className="mt-1 text-red-100/90">
                    This will permanently remove your unverified pending account and invalidate any active verification code. You can sign up again anytime.
                  </p>
                  <div className="mt-3 flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={cancelLoading}
                      onClick={handleConfirmCancelPendingSignup}
                      className="rounded-lg bg-red-600 px-3.5 py-1.5 text-xs font-bold text-white transition hover:bg-red-500 disabled:opacity-50"
                    >
                      {cancelLoading ? "Deleting pending account..." : "Yes, delete pending account"}
                    </button>
                    <button
                      type="button"
                      disabled={cancelLoading}
                      onClick={() => setShowCancelConfirm(false)}
                      className="rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-1.5 text-xs font-semibold text-slate-200 transition hover:bg-slate-800 disabled:opacity-50"
                    >
                      Keep pending signup
                    </button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

        {/* STEP 3 — COMPLETE STUDENT PROFILE */}
        {mode === "complete_profile" && (
          <form onSubmit={handleCompleteProfile} className="mt-5 space-y-3.5">
            <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 px-4 py-3 text-xs text-indigo-200">
              Complete your verified academic profile for{" "}
              <strong>
                {onboardingInstitution?.institution_name || "your institution"}
              </strong>
              . These fields power deterministic placement eligibility checks.
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label
                  htmlFor="prof-name"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Full Name *
                </label>
                <input
                  id="prof-name"
                  type="text"
                  value={profName}
                  onChange={(e) => setProfName(e.target.value)}
                  required
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div>
                <label
                  htmlFor="prof-inst"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Institution (Verified)
                </label>
                <input
                  id="prof-inst"
                  type="text"
                  value={
                    onboardingInstitution
                      ? `${onboardingInstitution.institution_name} (${onboardingInstitution.institution_code})`
                      : "Verified Campus"
                  }
                  readOnly
                  className="w-full rounded-xl border border-slate-800 bg-slate-900/60 px-3 py-2 text-sm text-slate-400"
                />
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label
                  htmlFor="prof-degree"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Degree *
                </label>
                <input
                  id="prof-degree"
                  list="degree-options"
                  type="text"
                  value={profDegree}
                  onChange={(e) => setProfDegree(e.target.value)}
                  required
                  placeholder="e.g. B.Tech, M.Tech, MCA"
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
                <datalist id="degree-options">
                  {DEGREE_SUGGESTIONS.map((d) => (
                    <option key={d} value={d} />
                  ))}
                </datalist>
              </div>
              <div>
                <label
                  htmlFor="prof-branch"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Branch / Department *
                </label>
                <input
                  id="prof-branch"
                  list="branch-options"
                  type="text"
                  value={profBranch}
                  onChange={(e) => setProfBranch(e.target.value)}
                  required
                  placeholder="e.g. Computer Science, Mechanical"
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
                <datalist id="branch-options">
                  {BRANCH_SUGGESTIONS.map((b) => (
                    <option key={b} value={b} />
                  ))}
                </datalist>
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-3">
              <div>
                <label
                  htmlFor="prof-grad-year"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Graduation Year *
                </label>
                <input
                  id="prof-grad-year"
                  type="number"
                  min="2020"
                  max="2035"
                  value={profGradYear}
                  onChange={(e) => setProfGradYear(e.target.value)}
                  required
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div>
                <label
                  htmlFor="prof-cgpa"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Current CGPA (0–10) *
                </label>
                <input
                  id="prof-cgpa"
                  type="number"
                  step="0.01"
                  min="0"
                  max="10"
                  value={profCgpa}
                  onChange={(e) => setProfCgpa(e.target.value)}
                  required
                  placeholder="8.25"
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div>
                <label
                  htmlFor="prof-backlogs"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Active Backlogs *
                </label>
                <input
                  id="prof-backlogs"
                  type="number"
                  min="0"
                  max="50"
                  value={profBacklogs}
                  onChange={(e) => setProfBacklogs(e.target.value)}
                  required
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label
                  htmlFor="prof-enroll"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Enrollment / Roll Number (optional)
                </label>
                <input
                  id="prof-enroll"
                  type="text"
                  value={profEnrollment}
                  onChange={(e) => setProfEnrollment(e.target.value)}
                  placeholder="e.g. 2023CS1045"
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div>
                <label
                  htmlFor="prof-phone"
                  className="mb-1 block text-xs font-semibold text-slate-300"
                >
                  Phone Number (optional)
                </label>
                <input
                  id="prof-phone"
                  type="tel"
                  value={profPhone}
                  onChange={(e) => setProfPhone(e.target.value)}
                  placeholder="+91 9876543210"
                  className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                />
              </div>
            </div>

            <button
              type="submit"
              disabled={loading}
              className="w-full rounded-xl bg-emerald-500 px-4 py-2.5 text-sm font-bold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
            >
              {loading ? "Saving profile..." : "Complete Profile & Continue to Login →"}
            </button>
          </form>
        )}

        {/* STEP 4 — SHARED LOGIN (STUDENTS, PLACEMENT OFFICERS & DEMO OFFICER EVALUATION) */}
        {mode === "login" && (
          <form onSubmit={handleLogin} className="mt-5 space-y-4">
            {demoOfficerContext ? (
              <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs text-emerald-100 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="font-bold text-white">
                    Placement Officer Demo Access (Assignment Evaluation)
                  </p>
                  <span className="rounded-full border border-emerald-400/40 bg-emerald-500/20 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-emerald-200">
                    Demo · PP-DEMO
                  </span>
                </div>
                <p className="leading-relaxed text-emerald-100/90">
                  Sign in below using the pre-provisioned Demo Placement Officer email and password documented in{" "}
                  <strong>README.md → Evaluator Access</strong>. For security, passwords are never embedded or displayed in the frontend, and authentication uses the same JWT, refresh-session, and RBAC protections as production accounts.
                </p>
                <p className="text-[11px] text-emerald-200/80 leading-relaxed">
                  Scoped exclusively to the <strong>PP-DEMO</strong> evaluation workspace with clearly labeled <strong>[Sample Demo]</strong> notices, students, applications, and analytics.
                </p>
                <div className="flex flex-wrap items-center gap-3 pt-1 text-[11px]">
                  <button
                    type="button"
                    onClick={() => switchMode("login")}
                    className="font-semibold text-white underline hover:text-emerald-200"
                  >
                    Switch to standard Student / Officer Sign In
                  </button>
                  <span className="text-emerald-400/50">·</span>
                  <button
                    type="button"
                    onClick={() => switchMode("invite")}
                    className="font-semibold text-emerald-200 underline hover:text-white"
                  >
                    Real Institution? Activate with Invite Token
                  </button>
                </div>
              </div>
            ) : (
              <div className="rounded-xl border border-slate-800 bg-[#0a1221] px-3.5 py-2.5 text-xs text-slate-300">
                <strong className="text-white">Student / Placement Officer Sign In</strong> — enter your registered email and password. You will be redirected automatically to your role workspace.
              </div>
            )}
            <div>
              <label
                htmlFor="login-email"
                className="mb-1.5 block text-xs font-semibold text-slate-300"
              >
                Email Address
              </label>
              <input
                id="login-email"
                type="email"
                value={loginEmail}
                onChange={(e) => setLoginEmail(e.target.value)}
                placeholder="you@campus.edu"
                autoComplete="email"
                required
                className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <PasswordInput
              id="login-password"
              label="Password"
              value={loginPassword}
              onChange={(e) => setLoginPassword(e.target.value)}
              placeholder="Enter your password"
              autoComplete="current-password"
            />

            <div className="flex items-center justify-between text-xs">
              <button
                type="button"
                onClick={() => switchMode("register")}
                className="font-semibold text-slate-400 hover:text-white"
              >
                New student? Create account
              </button>
              <button
                type="button"
                onClick={() => switchMode("forgot")}
                className="font-semibold text-indigo-400 hover:text-indigo-300"
              >
                Forgot password?
              </button>
            </div>

            <div>
              <label
                htmlFor="login-inst"
                className="mb-1 block text-[11px] font-semibold text-slate-400"
              >
                Institution Code (optional if you belong to one campus)
              </label>
              <input
                id="login-inst"
                type="text"
                value={loginInstCode}
                onChange={(e) => setLoginInstCode(e.target.value)}
                placeholder="e.g. PP-DEMO"
                className="w-full rounded-xl border border-slate-800 bg-[#0a1221] px-3.5 py-2 text-xs text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={loading}
              className="w-full rounded-xl bg-indigo-500 px-4 py-2.5 text-sm font-bold text-white transition hover:bg-indigo-400 disabled:opacity-50"
            >
              {loading
                ? "Signing in..."
                : demoOfficerContext
                ? "Sign In as Placement Officer (Demo)"
                : "Sign In"}
            </button>

            {!demoOfficerContext && (
              <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3.5 text-xs text-emerald-100">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <p className="font-bold text-white">Evaluating the Officer Portal?</p>
                    <p className="mt-0.5 text-[11px] text-emerald-100/85">
                      Test notice review, student directory, and analytics in the isolated PP-DEMO sandbox.
                    </p>
                  </div>
                  <a
                    href="/officer-demo"
                    onClick={(e) => {
                      e.preventDefault();
                      switchMode("officer_demo");
                    }}
                    className="inline-flex shrink-0 items-center rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-bold text-slate-950 transition hover:bg-emerald-400"
                  >
                    Continue as Placement Officer (Demo)
                  </a>
                </div>
              </div>
            )}

            <p className="pt-1 text-center text-[11px] text-slate-400">
              First-Time Institutional Officer with an admin-issued invite token?{" "}
              <a
                href="/officer-invite"
                onClick={(e) => {
                  e.preventDefault();
                  switchMode("invite");
                }}
                className="font-semibold text-indigo-400 hover:text-indigo-300 underline"
              >
                First-Time Institutional Officer Activation
              </a>
            </p>
          </form>
        )}

        {/* OFFICER INVITATION ACCEPTANCE (FIRST-TIME REAL INSTITUTIONAL REGISTRATION ONLY) */}
        {mode === "invite" && (
          <form onSubmit={handleAcceptInvite} className="mt-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-100">
              <span>
                Already have a Placement Officer account?
              </span>
              <a
                href="/login"
                onClick={(e) => {
                  e.preventDefault();
                  switchMode("login");
                }}
                className="inline-flex items-center rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-bold text-slate-950 transition hover:bg-emerald-400"
              >
                Sign In →
              </a>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-xs text-amber-100">
              <span>
                Evaluating PlacementPilot without an institutional invite token?
              </span>
              <a
                href="/officer-demo"
                onClick={(e) => {
                  e.preventDefault();
                  switchMode("officer_demo");
                }}
                className="inline-flex items-center rounded-lg border border-amber-400/50 bg-amber-500/20 px-3 py-1.5 text-xs font-bold text-amber-100 transition hover:bg-amber-500/30"
              >
                Continue as Placement Officer (Demo)
              </a>
            </div>

            <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 p-4 text-xs text-indigo-100 space-y-2">
              <p className="font-bold text-white">
                First-Time Institutional Officer Activation
              </p>
              <p className="text-indigo-100/90 leading-relaxed">
                This page is exclusively for <strong>real institutional deployments</strong> using a valid, unused one-time invitation token issued by your institution&apos;s authorized Placement Officer (via{" "}
                <strong>Officer Portal → Institution Settings → Officer Invitations</strong>) or a trusted PlacementPilot platform administrator.
              </p>
              <p className="text-[11px] text-indigo-200/80 leading-relaxed">
                <strong>First officer for a real campus?</strong>{" "}
                A trusted platform administrator provisions the initial one-time token via the controlled server bootstrap utility (never through a public signup bypass). Each token is bound to one email and institution, expires automatically, and cannot be reused once accepted or revoked.
              </p>
            </div>
            <div>
              <label
                htmlFor="inv-token"
                className="mb-1.5 block text-xs font-semibold text-slate-300"
              >
                Invitation Token
              </label>
              <input
                id="inv-token"
                type="text"
                value={invToken}
                onChange={(e) => setInvToken(e.target.value)}
                required
                placeholder="Paste your one-time invitation token"
                className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-sm text-white focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div>
              <label
                htmlFor="inv-name"
                className="mb-1.5 block text-xs font-semibold text-slate-300"
              >
                Full Name
              </label>
              <input
                id="inv-name"
                type="text"
                value={invName}
                onChange={(e) => setInvName(e.target.value)}
                required
                placeholder="Dr. Placement Officer"
                className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-sm text-white focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <PasswordInput
              id="inv-password"
              label="Choose Strong Password"
              value={invPassword}
              onChange={(e) => setInvPassword(e.target.value)}
              placeholder="8+ chars with upper, lower, digit, symbol"
              autoComplete="new-password"
            />
            <button
              type="submit"
              disabled={loading}
              className="w-full rounded-xl bg-indigo-500 px-4 py-2.5 text-sm font-bold text-white transition hover:bg-indigo-400 disabled:opacity-50"
            >
              {loading ? "Activating officer account..." : "Accept Officer Invitation"}
            </button>

            <p className="pt-1 text-center text-xs text-slate-400">
              Already have a Placement Officer account?{" "}
              <a
                href="/login"
                onClick={(e) => {
                  e.preventDefault();
                  switchMode("login");
                }}
                className="font-bold text-indigo-400 hover:text-indigo-300 underline"
              >
                Sign In
              </a>
            </p>
          </form>
        )}

        {/* FORGOT & UNIFIED EMAIL OTP PASSWORD RESET (STUDENTS & PLACEMENT OFFICERS) */}
        {mode === "forgot" && (
          <div className="mt-5 space-y-5">
            {/* 3-Step Password Reset Progress */}
            <div
              aria-label="Password reset progress"
              className="grid grid-cols-3 gap-1.5"
            >
              {PASSWORD_RESET_STEPS.map((step) => {
                const isCurrent = resetStep === step.num;
                const isCompleted = resetStep > step.num;
                return (
                  <div
                    key={step.num}
                    className={`rounded-xl border px-2 py-2 text-center transition ${
                      isCurrent
                        ? "border-indigo-500 bg-indigo-500/15 text-white"
                        : isCompleted
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        : "border-slate-800 bg-[#0a1221] text-slate-500"
                    }`}
                  >
                    <div className="text-[10px] font-extrabold uppercase tracking-wider">
                      Step {step.num}
                    </div>
                    <div className="mt-0.5 truncate text-[11px] font-semibold">
                      {step.label}
                    </div>
                  </div>
                );
              })}
            </div>

            {/* Step 1: Request 6-Digit Email OTP */}
            {resetStep === 1 && (
              <form onSubmit={handleForgot} className="space-y-4">
                <div className="rounded-xl border border-slate-800 bg-[#0a1221] px-3.5 py-2.5 text-xs text-slate-300">
                  Reset your password with a 6-digit email verification code — works identically for both{" "}
                  <strong className="text-white">Students</strong> and{" "}
                  <strong className="text-white">Placement Officers</strong>. No invitation token required.
                </div>
                <div>
                  <label
                    htmlFor="forgot-email"
                    className="mb-1.5 block text-xs font-semibold text-slate-300"
                  >
                    Registered Email Address
                  </label>
                  <input
                    id="forgot-email"
                    type="email"
                    value={forgotEmail}
                    onChange={(e) => setForgotEmail(e.target.value)}
                    required
                    autoComplete="email"
                    placeholder="you@campus.edu"
                    className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
                  />
                </div>
                <button
                  type="submit"
                  disabled={loading}
                  className="w-full rounded-xl bg-indigo-500 px-4 py-2.5 text-sm font-bold text-white transition hover:bg-indigo-400 disabled:opacity-50"
                >
                  {loading ? "Sending OTP..." : "Send OTP"}
                </button>
              </form>
            )}

            {/* Step 2: Verify 6-Digit OTP */}
            {resetStep === 2 && (
              <div className="space-y-4">
                <div className="rounded-xl border border-slate-800 bg-[#0a1221] p-4">
                  <p className="text-xs font-semibold text-slate-300">
                    Password reset code sent to
                  </p>
                  <p className="mt-1 text-sm font-bold text-white">{forgotEmail}</p>
                  <p className="mt-1.5 text-xs text-slate-400">
                    Check your inbox (and spam folder) for your 6-digit password reset OTP and enter it below.
                  </p>
                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    {resetOtpSecondsLeft > 0 && !resetOtpExpired ? (
                      <span className="font-medium text-slate-300">
                        Code expires in{" "}
                        <span className="font-mono font-bold text-indigo-300">
                          {formatCountdown(resetOtpSecondsLeft)}
                        </span>
                      </span>
                    ) : (
                      <span className="font-semibold text-amber-300">
                        Your verification code has expired.
                      </span>
                    )}
                    {resetResendCooldown > 0 && (
                      <span className="text-slate-400">
                        Resend available in {resetResendCooldown}s
                      </span>
                    )}
                  </div>
                </div>

                {(resetOtpExpired || resetOtpSecondsLeft === 0) && (
                  <div
                    role="status"
                    className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3.5 text-xs text-amber-100"
                  >
                    <p className="font-bold text-amber-200">
                      Your verification code has expired.
                    </p>
                    <p className="mt-1 text-amber-100/90">
                      Click Resend OTP below to receive a fresh 6-digit password reset code.
                    </p>
                  </div>
                )}

                <form onSubmit={handleVerifyResetOtp} className="space-y-4">
                  <div>
                    <label
                      htmlFor="reset-otp-input"
                      className="mb-1.5 block text-xs font-semibold text-slate-300"
                    >
                      6-Digit Verification Code
                    </label>
                    <input
                      id="reset-otp-input"
                      type="text"
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      maxLength={6}
                      value={resetOtpCode}
                      onChange={(e) =>
                        setResetOtpCode(e.target.value.replace(/\D/g, "").slice(0, 6))
                      }
                      placeholder="000000"
                      required
                      className="w-full rounded-xl border border-slate-700 bg-[#0a1221] px-4 py-3 text-center font-mono text-2xl font-bold tracking-[0.4em] text-white placeholder-slate-600 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={loading || resetResendLoading || resetOtpCode.length !== 6}
                    className="w-full rounded-xl bg-indigo-500 px-4 py-2.5 text-sm font-bold text-white transition hover:bg-indigo-400 disabled:opacity-50"
                  >
                    {loading ? "Verifying OTP..." : "Verify OTP"}
                  </button>
                </form>

                <div className="flex flex-col gap-2 sm:flex-row">
                  <button
                    type="button"
                    disabled={resetResendCooldown > 0 || loading || resetResendLoading}
                    onClick={handleResendResetOtp}
                    className="flex-1 rounded-xl border border-indigo-500/40 bg-indigo-500/15 px-3.5 py-2 text-xs font-bold text-indigo-200 transition hover:bg-indigo-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {resetResendLoading
                      ? "Sending new OTP..."
                      : resetResendCooldown > 0
                      ? `Resend OTP in ${resetResendCooldown}s`
                      : "Resend OTP"}
                  </button>
                  <button
                    type="button"
                    disabled={loading || resetResendLoading}
                    onClick={() => {
                      setError("");
                      setNotice("");
                      setResetOtpCode("");
                      setResetStep(1);
                    }}
                    className="flex-1 rounded-xl border border-slate-700 bg-slate-900/60 px-3.5 py-2 text-xs font-semibold text-slate-300 transition hover:bg-slate-800 disabled:opacity-50"
                  >
                    Change Email
                  </button>
                </div>
              </div>
            )}

            {/* Step 3: Set New Password */}
            {resetStep === 3 && (
              <form onSubmit={handleReset} className="space-y-4">
                <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-100">
                  Email verified for <strong className="text-white">{forgotEmail}</strong>. Choose a new strong password below.
                </div>
                <PasswordInput
                  id="reset-new-password"
                  label="New Password"
                  value={resetNewPass}
                  onChange={(e) => setResetNewPass(e.target.value)}
                  placeholder="Create a strong new password"
                  autoComplete="new-password"
                  helperText="At least 8 characters including uppercase, lowercase, a number, and a symbol."
                />
                <PasswordInput
                  id="reset-confirm-password"
                  label="Confirm New Password"
                  value={resetConfirmPass}
                  onChange={(e) => setResetConfirmPass(e.target.value)}
                  placeholder="Re-enter your new password"
                  autoComplete="new-password"
                />
                <button
                  type="submit"
                  disabled={loading}
                  className="w-full rounded-xl bg-emerald-500 px-4 py-2.5 text-sm font-bold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
                >
                  {loading ? "Updating Password..." : "Update Password"}
                </button>
              </form>
            )}

            <p className="border-t border-slate-800 pt-3 text-center text-xs text-slate-400">
              Remembered your password?{" "}
              <a
                href="/login"
                onClick={(e) => {
                  e.preventDefault();
                  switchMode("login");
                }}
                className="font-bold text-indigo-400 underline hover:text-indigo-300"
              >
                Sign In
              </a>
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
