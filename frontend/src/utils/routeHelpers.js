export const PUBLIC_AUTH_ROUTES = {
  "/login": "login",
  "/officer-demo": "officer_demo",
  "/signup": "register",
  "/register": "register",
  "/officer-invite": "invite",
  "/forgot-password": "forgot",
  "/reset-password": "forgot",
};

export function isOfficerRole(role) {
  return role === "PLACEMENT_OFFICER" || role === "INSTITUTION_ADMIN";
}

export function defaultDashboardForRole(role) {
  return isOfficerRole(role) ? "/officer/dashboard" : "/student/dashboard";
}

export function isProtectedRoute(pathname) {
  const path = (pathname || "/").toLowerCase();
  const isProtectedStudent = path.startsWith("/student");
  const isProtectedOfficer =
    path.startsWith("/officer") &&
    path !== "/officer-invite" &&
    path !== "/officer-demo";
  return isProtectedStudent || isProtectedOfficer;
}

export function shouldBlockForBootstrap(pathname, bootstrapping) {
  return Boolean(bootstrapping && isProtectedRoute(pathname));
}
