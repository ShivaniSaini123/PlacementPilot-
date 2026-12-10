import { Compass } from "lucide-react";

export default function BrandLogo({
  subtitle = "",
  onClick = null,
  size = "md",
  dark = false,
}) {
  const iconBox =
    size === "sm"
      ? "h-8 w-8 rounded-lg"
      : size === "lg"
      ? "h-11 w-11 rounded-xl"
      : "h-9 w-9 rounded-xl";
  const titleCls =
    size === "sm" ? "text-sm" : size === "lg" ? "text-xl" : "text-base";

  const inner = (
    <span className="inline-flex items-center gap-2.5 text-left">
      <span
        className={`flex shrink-0 items-center justify-center bg-gradient-to-br from-indigo-600 via-blue-600 to-slate-900 text-white shadow-md shadow-indigo-600/20 ${iconBox}`}
      >
        <Compass className={size === "sm" ? "h-4 w-4" : "h-5 w-5"} strokeWidth={2.4} />
      </span>
      <span className="min-w-0">
        <span
          className={`block font-extrabold tracking-tight ${titleCls} ${
            dark ? "text-white" : "text-slate-900 dark:text-white"
          }`}
        >
          Placement<span className="text-indigo-600 dark:text-indigo-400">Pilot</span>
        </span>
        {subtitle && (
          <span
            className={`block truncate text-[11px] font-medium ${
              dark ? "text-slate-400" : "text-slate-500 dark:text-slate-400"
            }`}
          >
            {subtitle}
          </span>
        )}
      </span>
    </span>
  );

  if (onClick) {
    return (
      <button
        type="button"
        onClick={onClick}
        className="inline-flex items-center rounded-xl focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
      >
        {inner}
      </button>
    );
  }
  return inner;
}
