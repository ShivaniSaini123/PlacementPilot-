import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  PUBLIC_AUTH_ROUTES,
  defaultDashboardForRole,
  isOfficerRole,
  isProtectedRoute,
  shouldBlockForBootstrap,
} from "../src/utils/routeHelpers.js";

describe("routeHelpers", () => {
  it("does not block landing page or public auth routes during bootstrap", () => {
    const publicPaths = ["/", ...Object.keys(PUBLIC_AUTH_ROUTES)];
    for (const path of publicPaths) {
      assert.equal(isProtectedRoute(path), false, `${path} should be public`);
      assert.equal(
        shouldBlockForBootstrap(path, true),
        false,
        `${path} should not block rendering while bootstrapping`
      );
    }
  });

  it("blocks protected student and officer routes while bootstrapping", () => {
    const protectedPaths = [
      "/student/dashboard",
      "/student/opportunities",
      "/student/applications",
      "/officer/dashboard",
      "/officer/notices",
      "/officer/settings",
    ];
    for (const path of protectedPaths) {
      assert.equal(isProtectedRoute(path), true, `${path} should be protected`);
      assert.equal(
        shouldBlockForBootstrap(path, true),
        true,
        `${path} should block rendering while bootstrapping`
      );
      assert.equal(
        shouldBlockForBootstrap(path, false),
        false,
        `${path} should render once bootstrapping completes`
      );
    }
  });

  it("treats officer-demo and officer-invite as public routes", () => {
    assert.equal(isProtectedRoute("/officer-demo"), false);
    assert.equal(isProtectedRoute("/officer-invite"), false);
    assert.equal(shouldBlockForBootstrap("/officer-demo", true), false);
    assert.equal(shouldBlockForBootstrap("/officer-invite", true), false);
  });

  it("maps roles and default dashboards accurately", () => {
    assert.equal(isOfficerRole("STUDENT"), false);
    assert.equal(isOfficerRole("PLACEMENT_OFFICER"), true);
    assert.equal(isOfficerRole("INSTITUTION_ADMIN"), true);

    assert.equal(defaultDashboardForRole("STUDENT"), "/student/dashboard");
    assert.equal(defaultDashboardForRole("PLACEMENT_OFFICER"), "/officer/dashboard");
    assert.equal(defaultDashboardForRole("INSTITUTION_ADMIN"), "/officer/dashboard");
  });
});
