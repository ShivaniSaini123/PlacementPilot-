import { useCallback, useEffect, useState } from "react";

function getCurrentPath() {
  if (typeof window === "undefined") return "/";
  const raw = window.location.pathname || "/";
  return raw.length > 1 ? raw.replace(/\/+$/, "") : "/";
}

export function useRouter() {
  const [pathname, setPathname] = useState(getCurrentPath);

  useEffect(() => {
    const onPopState = () => setPathname(getCurrentPath());
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const navigate = useCallback((to, { replace = false } = {}) => {
    const normalized = to && to.length > 1 ? to.replace(/\/+$/, "") : to || "/";
    if (typeof window !== "undefined") {
      if (window.location.pathname !== normalized) {
        if (replace) {
          window.history.replaceState({}, "", normalized);
        } else {
          window.history.pushState({}, "", normalized);
        }
      }
      window.scrollTo({ top: 0, behavior: "instant" });
    }
    setPathname(normalized);
  }, []);

  return { pathname, navigate };
}
