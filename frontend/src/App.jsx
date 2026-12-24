import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { ShieldAlert } from "lucide-react";
import BrandLogo from "./components/BrandLogo.jsx";
import { useRouter } from "./hooks/useRouter.js";
import { useTheme } from "./hooks/useTheme.js";
import LandingPage from "./pages/LandingPage.jsx";
import {
  clearAuthSession,
  fetchCurrentUser,
  logoutUser,
  refreshAuthSession,
  setSessionExpiredHandler,
} from "./services/agentApi.js";
import {
  PUBLIC_AUTH_ROUTES,
  defaultDashboardForRole,
  isOfficerRole,
  isProtectedRoute,
  shouldBlockForBootstrap,
} from "./utils/routeHelpers.js";

const AuthScreens = lazy(() => import("./components/AuthScreens.jsx"));
const OfficerPortal = lazy(() => import("./components/OfficerPortal.jsx"));
const StudentPortal = lazy(() => import("./pages/StudentPortal.jsx"));

function RouteFallback({ message = "Loading workspace..." }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex min-h-screen flex-col items-center justify-center gap-3 bg-slate-50 text-sm text-slate-600 dark:bg-slate-950 dark:text-slate-400"
    >
      <BrandLogo />
      <div className="h-5 w-5 animate-spin rounded-full border-2 border-indigo-500 border-t-transparent" />
      <p className="text-xs font-medium">{message}</p>
    </div>
  );
}

export default function App() {
  const { pathname, navigate } = useRouter();
  const { isDark, toggleTheme } = useTheme();
  const [authIdentity, setAuthIdentity] = useState(null);
  const [bootstrapping, setBootstrapping] = useState(true);
  const [sessionMessage, setSessionMessage] = useState("");

  const handleSessionExpired = useCallback(() => {
    clearAuthSession();
    setAuthIdentity(null);
    setSessionMessage("Your session expired. Please sign in again.");
    navigate("/login", { replace: true });
  }, [navigate]);

  useEffect(() => {
    setSessionExpiredHandler(handleSessionExpired);
    let active = true;
    refreshAuthSession()
      .then(async (res) => {
        if (!active || !res || !res.access_token) return;
        const verifiedMe = await fetchCurrentUser();
        if (active && verifiedMe && verifiedMe.user && verifiedMe.membership) {
          setAuthIdentity(verifiedMe);
        }
      })
      .catch(() => {
        // No active session cookie -> unauthenticated visitor
      })
      .finally(() => {
        if (active) setBootstrapping(false);
      });
    return () => {
      active = false;
      setSessionExpiredHandler(null);
    };
  }, [handleSessionExpired]);

  const handleAuthenticated = useCallback(
    (identityData) => {
      setSessionMessage("");
      setAuthIdentity(identityData);
      const role = identityData?.membership?.role;
      navigate(defaultDashboardForRole(role), { replace: true });
    },
    [navigate]
  );

  const handleLogout = useCallback(async () => {
    await logoutUser();
    setAuthIdentity(null);
    setSessionMessage("You have been signed out.");
    navigate("/", { replace: true });
  }, [navigate]);

  const isAuthenticated = Boolean(
    authIdentity && authIdentity.user && authIdentity.membership
  );
  const role = authIdentity?.membership?.role || null;
  const officer = isOfficerRole(role);

  // Route guard effects (no side-effects during render)
  useEffect(() => {
    if (bootstrapping) return;

    const isProtectedStudent = pathname.startsWith("/student");
    const isProtectedOfficer =
      pathname.startsWith("/officer") &&
      pathname !== "/officer-invite" &&
      pathname !== "/officer-demo";

    if (!isAuthenticated) {
      if (isProtectedStudent || isProtectedOfficer) {
        setSessionMessage("Please sign in to access your PlacementPilot workspace.");
        navigate("/login", { replace: true });
      }
      return;
    }

    // Authenticated user on public/auth paths -> redirect cleanly to their role dashboard
    if (pathname === "/" || Boolean(PUBLIC_AUTH_ROUTES[pathname])) {
      navigate(defaultDashboardForRole(role), { replace: true });
      return;
    }

    // Officer visiting student routes -> redirect to officer dashboard
    if (officer && isProtectedStudent) {
      navigate("/officer/dashboard", { replace: true });
    }
  }, [bootstrapping, isAuthenticated, officer, pathname, role, navigate]);

  if (shouldBlockForBootstrap(pathname, bootstrapping)) {
    return <RouteFallback message="Loading PlacementPilot..." />;
  }

  // Unauthenticated routes: "/" -> Public Landing Page, auth paths -> AuthScreens
  if (!isAuthenticated) {
    const authMode = PUBLIC_AUTH_ROUTES[pathname];
    if (authMode) {
      return (
        <Suspense fallback={<RouteFallback message="Loading sign in..." />}>
          <AuthScreens
            initialMode={authMode}
            onAuthenticated={handleAuthenticated}
            sessionMessage={sessionMessage}
            onNavigate={navigate}
            isDark={isDark}
            onToggleTheme={toggleTheme}
          />
        </Suspense>
      );
    }

    return (
      <LandingPage
        onNavigate={navigate}
        isDark={isDark}
        onToggleTheme={toggleTheme}
      />
    );
  }

  const accountKey = `${authIdentity.user.user_id}:${authIdentity.institution?.institution_id}:${role}`;

  // Student attempting to open /officer/* -> Explicit Access Denied screen
  if (!officer && pathname.startsWith("/officer")) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center bg-slate-50 px-4 text-center dark:bg-slate-950">
        <div className="max-w-md rounded-2xl border border-red-200 bg-white p-8 shadow-lg dark:border-red-500/30 dark:bg-slate-900">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-red-50 text-red-600 dark:bg-red-500/15 dark:text-red-400">
            <ShieldAlert className="h-6 w-6" />
          </div>
          <h1 className="mt-4 text-xl font-extrabold text-slate-900 dark:text-white">
            Access Denied
          </h1>
          <p className="mt-2 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
            The Placement Officer Portal is restricted to authorized campus Placement Officers. Your current account has the <strong>STUDENT</strong> role.
          </p>
          <button
            type="button"
            onClick={() => navigate("/student/dashboard", { replace: true })}
            className="mt-6 rounded-xl bg-indigo-600 px-5 py-2.5 text-xs font-bold text-white shadow-xs hover:bg-indigo-700"
          >
            Return to Student Dashboard
          </button>
        </div>
      </div>
    );
  }

  if (officer) {
    return (
      <div key={accountKey}>
        <Suspense fallback={<RouteFallback message="Loading Officer Portal..." />}>
          <OfficerPortal
            authIdentity={authIdentity}
            pathname={pathname}
            onNavigate={navigate}
            onLogout={handleLogout}
            isDark={isDark}
            onToggleTheme={toggleTheme}
          />
        </Suspense>
      </div>
    );
  }

  return (
    <div key={accountKey}>
      <Suspense fallback={<RouteFallback message="Loading Student Portal..." />}>
        <StudentPortal
          authIdentity={authIdentity}
          pathname={pathname}
          onNavigate={navigate}
          onLogout={handleLogout}
          isDark={isDark}
          onToggleTheme={toggleTheme}
        />
      </Suspense>
    </div>
  );
}
