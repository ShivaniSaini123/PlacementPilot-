import {
  ArrowRight,
  Bot,
  Briefcase,
  Building2,
  CalendarCheck,
  CheckCircle2,
  FileSearch,
  FileText,
  Globe,
  GraduationCap,
  Layers,
  Lock,
  Moon,
  ShieldCheck,
  Sparkles,
  Sun,
  Target,
  Users,
} from "lucide-react";
import BrandLogo from "../components/BrandLogo.jsx";

const FEATURE_CARDS = [
  {
    icon: Globe,
    title: "Unified On-Campus & Off-Campus Hub",
    description:
      "Discover officer-published campus drives, pool-campus openings, and internet-sourced internships in one personalized feed without duplicates.",
    accent: "bg-indigo-50 text-indigo-600 dark:bg-indigo-500/15 dark:text-indigo-300",
  },
  {
    icon: ShieldCheck,
    title: "Deterministic AI Eligibility Engine",
    description:
      "Every opportunity is evaluated strictly in Python against CGPA/CPI, branch, degree, graduation batch, backlogs, and academic history — never guessed by an LLM.",
    accent: "bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300",
  },
  {
    icon: FileSearch,
    title: "Notice & PDF Intelligence",
    description:
      "Upload placement PDFs, emails, or WhatsApp announcements to extract compensation, rounds, deadlines, and cutoffs with page-level source evidence.",
    accent: "bg-sky-50 text-sky-600 dark:bg-sky-500/15 dark:text-sky-300",
  },
  {
    icon: CalendarCheck,
    title: "10-Stage Application & Interview Tracker",
    description:
      "Track every application from Interested and Online Assessment through Shortlisted, Interviews, and Offers with an append-only timeline.",
    accent: "bg-violet-50 text-violet-600 dark:bg-violet-500/15 dark:text-violet-300",
  },
  {
    icon: Bot,
    title: "Custom Agentic Placement Copilot",
    description:
      "Ask natural-language placement questions powered by a secure tool-calling agent loop with full execution trace observability and offline fallback.",
    accent: "bg-blue-50 text-blue-600 dark:bg-blue-500/15 dark:text-blue-300",
  },
  {
    icon: Lock,
    title: "Multi-Institution RBAC & Privacy",
    description:
      "Strict tenant isolation ensures campus notices, student profiles, and officer analytics stay private to each verified institution.",
    accent: "bg-amber-50 text-amber-600 dark:bg-amber-500/15 dark:text-amber-300",
  },
];

const HOW_IT_WORKS = [
  {
    step: "01",
    title: "Sign Up & Verify Campus Email",
    description:
      "Students register under their institution and verify their identity via a secure 6-digit email OTP. Placement Officers onboard via authorized one-time invitations.",
  },
  {
    step: "02",
    title: "Complete Academic Profile",
    description:
      "Save degree, branch, graduation batch, CGPA/CPI scale, backlogs, and optional Class 10/12 academic details once to power instant eligibility checks.",
  },
  {
    step: "03",
    title: "Explore Verified Opportunities",
    description:
      "Browse your personalized For You feed combining ON-CAMPUS, POOL-CAMPUS, and OFF-CAMPUS openings ranked by eligibility, batch match, and deadlines.",
  },
  {
    step: "04",
    title: "Prepare, Apply & Track to Offer",
    description:
      "Follow generated preparation checklists, log assessment & interview rounds, and stay synced with campus placement cell announcements.",
  },
];

export default function LandingPage({ onNavigate, isDark, onToggleTheme }) {
  return (
    <div className="min-h-screen bg-white text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      {/* Modern Sticky Navigation Bar */}
      <header className="sticky top-0 z-40 border-b border-slate-200/80 bg-white/90 backdrop-blur-md dark:border-slate-800 dark:bg-slate-950/90">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-4 py-3.5 sm:px-6 lg:px-8">
          <BrandLogo onClick={() => onNavigate("/")} />

          <nav
            aria-label="Landing navigation"
            className="hidden items-center gap-7 text-sm font-medium text-slate-600 md:flex dark:text-slate-300"
          >
            <a href="#features" className="transition hover:text-indigo-600 dark:hover:text-indigo-400">
              Features
            </a>
            <a href="#opportunities" className="transition hover:text-indigo-600 dark:hover:text-indigo-400">
              Opportunities
            </a>
            <a href="#eligibility" className="transition hover:text-indigo-600 dark:hover:text-indigo-400">
              AI Eligibility
            </a>
            <a href="#roles" className="transition hover:text-indigo-600 dark:hover:text-indigo-400">
              Students & Officers
            </a>
            <a href="#how-it-works" className="transition hover:text-indigo-600 dark:hover:text-indigo-400">
              How It Works
            </a>
          </nav>

          <div className="flex shrink-0 items-center gap-1.5 sm:gap-2.5">
            <button
              type="button"
              onClick={onToggleTheme}
              aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
              className="rounded-xl border border-slate-200 p-2 text-slate-600 transition hover:bg-slate-100 dark:border-slate-800 dark:text-slate-300 dark:hover:bg-slate-900"
            >
              {isDark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
            <button
              type="button"
              onClick={() => onNavigate("/login")}
              className="whitespace-nowrap rounded-xl px-2.5 py-2 text-xs font-semibold text-slate-700 transition hover:bg-slate-100 sm:px-4 sm:text-sm dark:text-slate-200 dark:hover:bg-slate-900"
            >
              Sign In
            </button>
            <button
              type="button"
              onClick={() => onNavigate("/signup")}
              className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-xl bg-indigo-600 px-3 py-2 text-xs font-semibold text-white shadow-sm shadow-indigo-600/25 transition hover:bg-indigo-700 sm:gap-1.5 sm:px-4 sm:text-sm"
            >
              Get Started
              <ArrowRight className="h-3.5 w-3.5 sm:h-4 sm:w-4" />
            </button>
          </div>
        </div>
      </header>

      {/* Hero Section */}
      <section className="relative overflow-hidden border-b border-slate-200/70 bg-gradient-to-b from-indigo-50/70 via-white to-white pt-16 pb-20 dark:border-slate-800 dark:from-indigo-950/30 dark:via-slate-950 dark:to-slate-950 sm:pt-24 sm:pb-28">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="grid items-center gap-12 lg:grid-cols-12">
            <div className="lg:col-span-6">
              <div className="inline-flex items-center gap-2 rounded-full border border-indigo-200 bg-indigo-50 px-3.5 py-1 text-xs font-semibold text-indigo-700 dark:border-indigo-500/30 dark:bg-indigo-500/10 dark:text-indigo-300">
                <Sparkles className="h-3.5 w-3.5" />
                Multi-Institution AI Campus Placement Platform
              </div>

              <h1 className="mt-5 text-4xl font-extrabold tracking-tight text-slate-900 sm:text-5xl lg:text-[3.25rem] lg:leading-[1.1] dark:text-white">
                Your Career Journey.{" "}
                <span className="bg-gradient-to-r from-indigo-600 to-blue-600 bg-clip-text text-transparent dark:from-indigo-400 dark:to-sky-400">
                  One Intelligent Placement Platform.
                </span>
              </h1>

              <p className="mt-5 max-w-xl text-base leading-relaxed text-slate-600 sm:text-lg dark:text-slate-300">
                PlacementPilot unites campus placement notices, off-campus internship discovery, deterministic eligibility verification, preparation plans, and 10-stage application tracking for students and Placement Cells.
              </p>

              <div className="mt-8 flex flex-wrap items-center gap-3.5">
                <button
                  type="button"
                  onClick={() => onNavigate("/signup")}
                  className="inline-flex items-center gap-2 rounded-xl bg-indigo-600 px-6 py-3.5 text-sm font-bold text-white shadow-lg shadow-indigo-600/25 transition hover:bg-indigo-700"
                >
                  Student Sign Up
                  <ArrowRight className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={() => onNavigate("/login")}
                  className="inline-flex items-center gap-2 rounded-xl border border-slate-300 bg-white px-5 py-3.5 text-sm font-bold text-slate-800 shadow-xs transition hover:border-indigo-300 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-white dark:hover:border-indigo-500"
                >
                  Sign In
                </button>
                <button
                  type="button"
                  onClick={() => onNavigate("/officer-demo")}
                  className="inline-flex items-center gap-2 rounded-xl border border-emerald-300 bg-emerald-50 px-5 py-3.5 text-sm font-bold text-emerald-800 shadow-xs transition hover:bg-emerald-100 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-200 dark:hover:bg-emerald-500/25"
                >
                  <Building2 className="h-4 w-4" />
                  Continue as Placement Officer (Demo)
                </button>
              </div>
              <p className="mt-3 text-xs text-slate-600 dark:text-slate-400">
                Real institution administrator or invited TPO?{" "}
                <button
                  type="button"
                  onClick={() => onNavigate("/officer-invite")}
                  className="font-semibold text-indigo-600 underline transition hover:text-indigo-700 dark:text-indigo-400 dark:hover:text-indigo-300"
                >
                  First-Time Institutional Officer Activation →
                </button>
              </p>

              <div className="mt-8 grid grid-cols-1 gap-3 border-t border-slate-200 pt-6 text-xs font-medium text-slate-600 sm:grid-cols-3 dark:border-slate-800 dark:text-slate-400">
                <div className="flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                  <span>Deterministic Python Eligibility</span>
                </div>
                <div className="flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                  <span>On-Campus & Off-Campus Feed</span>
                </div>
                <div className="flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                  <span>Institution-Scoped Privacy</span>
                </div>
              </div>
            </div>

            <div className="lg:col-span-6">
              <div className="relative rounded-2xl border border-slate-200/90 bg-white p-2 shadow-2xl shadow-indigo-900/10 dark:border-slate-800 dark:bg-slate-900">
                <img
                  src="/assets/hero-dashboard-preview.jpg"
                  alt="PlacementPilot unified campus placement dashboard preview showing opportunities, eligibility checks, and application stages"
                  decoding="async"
                  fetchPriority="high"
                  className="w-full rounded-xl object-cover"
                />
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Core Features Grid */}
      <section id="features" className="py-20 sm:py-24">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="mx-auto max-w-2xl text-center">
            <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-600 dark:text-indigo-400">
              Platform Capabilities
            </p>
            <h2 className="mt-2 text-3xl font-extrabold tracking-tight text-slate-900 sm:text-4xl dark:text-white">
              Built for transparent, reliable campus placements
            </h2>
            <p className="mt-3 text-base text-slate-600 dark:text-slate-400">
              Every workflow combines structured data extraction, verifiable eligibility rules, and clear execution tracking.
            </p>
          </div>

          <div className="mt-14 grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
            {FEATURE_CARDS.map((card) => {
              const Icon = card.icon;
              return (
                <div
                  key={card.title}
                  className="group rounded-2xl border border-slate-200 bg-white p-6 shadow-xs transition hover:-translate-y-0.5 hover:border-indigo-300 hover:shadow-md dark:border-slate-800 dark:bg-slate-900 dark:hover:border-indigo-500/50"
                >
                  <div className={`inline-flex h-11 w-11 items-center justify-center rounded-xl ${card.accent}`}>
                    <Icon className="h-5 w-5" />
                  </div>
                  <h3 className="mt-4 text-base font-bold text-slate-900 dark:text-white">
                    {card.title}
                  </h3>
                  <p className="mt-2 text-sm leading-relaxed text-slate-600 dark:text-slate-400">
                    {card.description}
                  </p>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* On-Campus & Off-Campus Opportunities Showcase */}
      <section
        id="opportunities"
        className="border-y border-slate-200/80 bg-slate-50 py-20 dark:border-slate-800 dark:bg-slate-900/50 sm:py-24"
      >
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="grid items-center gap-10 lg:grid-cols-12">
            <div className="lg:col-span-5">
              <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-600 dark:text-indigo-400">
                Unified Opportunity Discovery
              </p>
              <h2 className="mt-2 text-3xl font-extrabold tracking-tight text-slate-900 dark:text-white">
                On-Campus, Pool-Campus, and Off-Campus — unified with honest labels
              </h2>
              <p className="mt-3 text-sm leading-relaxed text-slate-600 dark:text-slate-300">
                Stop jumping across scattered PDFs, emails, and job portals. PlacementPilot classifies every opening strictly from source evidence, deduplicates multi-provider listings, and clearly separates monthly internship stipends from annual CTC.
              </p>
              <ul className="mt-6 space-y-3 text-sm text-slate-700 dark:text-slate-300">
                <li className="flex items-start gap-2.5">
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                  <span>
                    <strong>ON-CAMPUS & POOL-CAMPUS:</strong> Officer-approved institution notices with verified cutoffs and deadlines.
                  </span>
                </li>
                <li className="flex items-start gap-2.5">
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-sky-600 dark:text-sky-400" />
                  <span>
                    <strong>OFF-CAMPUS:</strong> Live internet listings from configured job providers with original links and freshness checks.
                  </span>
                </li>
                <li className="flex items-start gap-2.5">
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-indigo-600 dark:text-indigo-400" />
                  <span>
                    <strong>Personalized For You feed:</strong> Eligible opportunities ranked first, with ineligible items accessible separately along with exact rejection reasons.
                  </span>
                </li>
              </ul>
            </div>

            <div className="grid gap-4 sm:grid-cols-2 lg:col-span-7">
              <div className="rounded-2xl border border-emerald-200 bg-white p-5 shadow-sm dark:border-emerald-500/25 dark:bg-slate-900">
                <div className="flex items-center justify-between gap-2">
                  <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-bold text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">
                    ON-CAMPUS
                  </span>
                  <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-bold text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">
                    ELIGIBLE
                  </span>
                </div>
                <h3 className="mt-3 text-base font-bold text-slate-900 dark:text-white">
                  Campus Placement Notices
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
                  Uploaded PDFs and campus emails reviewed by your Placement Officer with branch rules, CGPA cutoffs, backlog policies, and selection round schedules.
                </p>
              </div>

              <div className="rounded-2xl border border-sky-200 bg-white p-5 shadow-sm dark:border-sky-500/25 dark:bg-slate-900">
                <div className="flex items-center justify-between gap-2">
                  <span className="rounded-full bg-sky-100 px-2.5 py-0.5 text-[11px] font-bold text-sky-700 dark:bg-sky-500/15 dark:text-sky-300">
                    OFF-CAMPUS
                  </span>
                  <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] font-bold text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                    DEDUPLICATED
                  </span>
                </div>
                <h3 className="mt-3 text-base font-bold text-slate-900 dark:text-white">
                  Internet Job & Internship Search
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
                  Search SDE, Backend, and Full-Stack internships across configured providers with compensation normalization, link checks, and persistent search history.
                </p>
              </div>

              <div className="rounded-2xl border border-violet-200 bg-white p-5 shadow-sm dark:border-violet-500/25 dark:bg-slate-900">
                <div className="flex items-center justify-between gap-2">
                  <span className="rounded-full bg-violet-100 px-2.5 py-0.5 text-[11px] font-bold text-violet-700 dark:bg-violet-500/15 dark:text-violet-300">
                    POOL-CAMPUS
                  </span>
                  <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-[11px] font-bold text-amber-800 dark:bg-amber-500/15 dark:text-amber-200">
                    VERIFIED EVIDENCE
                  </span>
                </div>
                <h3 className="mt-3 text-base font-bold text-slate-900 dark:text-white">
                  Pool & Joint Campus Drives
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
                  Explicitly distinguished from college-only drives so students always know the exact recruitment format and registration workflow.
                </p>
              </div>

              <div className="rounded-2xl border border-indigo-200 bg-white p-5 shadow-sm dark:border-indigo-500/25 dark:bg-slate-900">
                <div className="flex items-center justify-between gap-2">
                  <span className="rounded-full bg-indigo-100 px-2.5 py-0.5 text-[11px] font-bold text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300">
                    SAVED & COMPARED
                  </span>
                  <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-[11px] font-bold text-indigo-700 dark:bg-indigo-500/10 dark:text-indigo-300">
                    SIDE-BY-SIDE
                  </span>
                </div>
                <h3 className="mt-3 text-base font-bold text-slate-900 dark:text-white">
                  Compare Offers & Track Stages
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
                  Compare compensation, work mode, branches, and eligibility criteria side-by-side before saving or logging applications.
                </p>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* AI Eligibility Checking & Application Tracking Section */}
      <section id="eligibility" className="py-20 sm:py-24">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="grid items-center gap-12 lg:grid-cols-12">
            <div className="order-2 lg:order-1 lg:col-span-6">
              <div className="rounded-2xl border border-slate-200 bg-slate-50 p-3 shadow-lg dark:border-slate-800 dark:bg-slate-900">
                <img
                  src="/assets/ai-eligibility-illustration.jpg"
                  alt="Illustration of AI notice extraction and deterministic eligibility verification across CGPA, branch, and backlogs"
                  loading="lazy"
                  decoding="async"
                  className="w-full rounded-xl object-cover"
                />
              </div>
            </div>

            <div className="order-1 lg:order-2 lg:col-span-6">
              <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-600 dark:text-indigo-400">
                Zero Guesswork Eligibility & Tracking
              </p>
              <h2 className="mt-2 text-3xl font-extrabold tracking-tight text-slate-900 dark:text-white">
                Evidence-backed eligibility verdicts, preparation plans, and 10-stage tracking
              </h2>
              <p className="mt-3 text-sm leading-relaxed text-slate-600 dark:text-slate-300">
                PlacementPilot evaluates degree, branch, graduation batch, CGPA/CPI scale, active & historical backlogs, Class 10/12 percentages, and education gaps using deterministic rules — highlighting exact reasons and flagging missing profile data instead of assuming eligibility.
              </p>

              <div className="mt-6 space-y-4">
                <div className="flex gap-3.5 rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
                  <Target className="mt-0.5 h-5 w-5 shrink-0 text-indigo-600 dark:text-indigo-400" />
                  <div>
                    <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                      Five Transparent Verdicts
                    </h3>
                    <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">
                      Eligible, Conditionally Eligible, Needs Clarification, Unknown, or Not Eligible — always backed by criterion-level explanations and notice citations.
                    </p>
                  </div>
                </div>
                <div className="flex gap-3.5 rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
                  <FileText className="mt-0.5 h-5 w-5 shrink-0 text-blue-600 dark:text-blue-400" />
                  <div>
                    <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                      Documents, Prep Checklists & Application Timeline
                    </h3>
                    <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">
                      Turn approved notices into deadline-aware preparation tasks and track every assessment, shortlist, interview round, and offer from one timeline.
                    </p>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Student & Placement Officer Feature Sections */}
      <section
        id="roles"
        className="border-y border-slate-200/80 bg-slate-50 py-20 dark:border-slate-800 dark:bg-slate-900/50 sm:py-24"
      >
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="mx-auto max-w-2xl text-center">
            <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-600 dark:text-indigo-400">
              Purpose-Built Role Workspaces
            </p>
            <h2 className="mt-2 text-3xl font-extrabold tracking-tight text-slate-900 sm:text-4xl dark:text-white">
              Dedicated workspaces for Students and Placement Officers
            </h2>
          </div>

          <div className="mt-12 grid items-center gap-8 lg:grid-cols-12">
            <div className="space-y-6 lg:col-span-7">
              <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
                <div className="flex items-center gap-3">
                  <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-600 text-white">
                    <GraduationCap className="h-5 w-5" />
                  </div>
                  <div>
                    <h3 className="text-lg font-bold text-slate-900 dark:text-white">
                      For Students
                    </h3>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                      Personalized discovery, eligibility clarity, and interview readiness
                    </p>
                  </div>
                </div>
                <ul className="mt-4 grid gap-2.5 text-sm text-slate-700 sm:grid-cols-2 dark:text-slate-300">
                  <li className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-indigo-600 dark:text-indigo-400" />
                    Personalized Opportunities Hub
                  </li>
                  <li className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-indigo-600 dark:text-indigo-400" />
                    Instant branch & CGPA eligibility
                  </li>
                  <li className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-indigo-600 dark:text-indigo-400" />
                    Application & Interview Tracker
                  </li>
                  <li className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-indigo-600 dark:text-indigo-400" />
                    AI Placement Assistant & Prep Tasks
                  </li>
                </ul>
                <button
                  type="button"
                  onClick={() => onNavigate("/signup")}
                  className="mt-5 inline-flex items-center gap-1.5 text-sm font-bold text-indigo-600 hover:text-indigo-700 dark:text-indigo-400"
                >
                  Create Student Account <ArrowRight className="h-4 w-4" />
                </button>
              </div>

              <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
                <div className="flex items-center gap-3">
                  <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-slate-900 text-white dark:bg-emerald-600">
                    <Building2 className="h-5 w-5" />
                  </div>
                  <div>
                    <h3 className="text-lg font-bold text-slate-900 dark:text-white">
                      For Placement Officers
                    </h3>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                      Institution-scoped operations, notice approval, and real-time analytics
                    </p>
                  </div>
                </div>
                <ul className="mt-4 grid gap-2.5 text-sm text-slate-700 sm:grid-cols-2 dark:text-slate-300">
                  <li className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                    PDF Notice review & campus publishing
                  </li>
                  <li className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                    Filterable institution Student Directory
                  </li>
                  <li className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                    Per-drive eligibility & stage analytics
                  </li>
                  <li className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                    Controlled officer invitation management
                  </li>
                </ul>
                <div className="mt-5 flex flex-wrap items-center gap-3">
                  <button
                    type="button"
                    onClick={() => onNavigate("/officer-demo")}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-bold text-white shadow-xs transition hover:bg-emerald-700"
                  >
                    Continue as Placement Officer (Demo) <ArrowRight className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => onNavigate("/login")}
                    className="inline-flex items-center gap-1.5 text-sm font-bold text-indigo-600 hover:text-indigo-700 dark:text-indigo-400"
                  >
                    Officer Sign In <ArrowRight className="h-4 w-4" />
                  </button>
                  <button
                    type="button"
                    onClick={() => onNavigate("/officer-invite")}
                    className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-600 underline hover:text-indigo-600 dark:text-slate-300 dark:hover:text-indigo-400"
                  >
                    First-Time Institutional Officer Activation
                  </button>
                </div>
              </div>
            </div>

            <div className="lg:col-span-5">
              <div className="rounded-2xl border border-slate-200 bg-white p-3 shadow-lg dark:border-slate-800 dark:bg-slate-900">
                <img
                  src="/assets/campus-workflow-illustration.jpg"
                  alt="Students and campus placement officers collaborating across drives, eligibility checks, and interviews"
                  loading="lazy"
                  decoding="async"
                  className="w-full rounded-xl object-cover"
                />
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* How It Works Section */}
      <section id="how-it-works" className="py-20 sm:py-24">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="mx-auto max-w-2xl text-center">
            <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-600 dark:text-indigo-400">
              How It Works
            </p>
            <h2 className="mt-2 text-3xl font-extrabold tracking-tight text-slate-900 sm:text-4xl dark:text-white">
              From signup to placement offer in four clear steps
            </h2>
          </div>

          <div className="mt-14 grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
            {HOW_IT_WORKS.map((item) => (
              <div
                key={item.step}
                className="relative rounded-2xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900"
              >
                <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl bg-indigo-50 font-mono text-xs font-extrabold text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300">
                  {item.step}
                </span>
                <h3 className="mt-4 text-base font-bold text-slate-900 dark:text-white">
                  {item.title}
                </h3>
                <p className="mt-2 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
                  {item.description}
                </p>
              </div>
            ))}
          </div>

          {/* Bottom CTA */}
          <div className="mt-16 rounded-3xl bg-gradient-to-r from-slate-900 via-indigo-950 to-indigo-900 px-6 py-12 text-center text-white shadow-xl sm:px-12">
            <h2 className="text-2xl font-extrabold sm:text-3xl">
              Ready to streamline campus placement operations?
            </h2>
            <p className="mx-auto mt-3 max-w-xl text-sm text-indigo-100/90">
              Create your verified student account in minutes or sign in to access your institution&apos;s PlacementPortal.
            </p>
            <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
              <button
                type="button"
                onClick={() => onNavigate("/signup")}
                className="inline-flex items-center gap-2 rounded-xl bg-white px-6 py-3 text-sm font-bold text-slate-900 transition hover:bg-indigo-50"
              >
                Get Started as a Student
                <ArrowRight className="h-4 w-4" />
              </button>
              <button
                type="button"
                onClick={() => onNavigate("/login")}
                className="inline-flex items-center gap-2 rounded-xl border border-white/25 bg-white/10 px-6 py-3 text-sm font-bold text-white transition hover:bg-white/20"
              >
                Sign In to Workspace
              </button>
              <button
                type="button"
                onClick={() => onNavigate("/officer-demo")}
                className="inline-flex items-center gap-2 rounded-xl border border-emerald-400/50 bg-emerald-500/20 px-5 py-3 text-sm font-bold text-emerald-100 transition hover:bg-emerald-500/30"
              >
                Continue as Placement Officer (Demo)
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* Footer */}
      <footer className="border-t border-slate-200 bg-slate-50 py-10 dark:border-slate-800 dark:bg-slate-950">
        <div className="mx-auto flex max-w-7xl flex-col items-center justify-between gap-6 px-4 sm:flex-row sm:px-6 lg:px-8">
          <BrandLogo
            size="sm"
            subtitle="Multi-Institution Campus Placement Operations"
            onClick={() => onNavigate("/")}
          />
          <div className="flex flex-wrap items-center gap-6 text-xs font-medium text-slate-600 dark:text-slate-400">
            <button type="button" onClick={() => onNavigate("/signup")} className="hover:text-indigo-600 dark:hover:text-indigo-400">
              Student Sign Up
            </button>
            <button type="button" onClick={() => onNavigate("/login")} className="hover:text-indigo-600 dark:hover:text-indigo-400">
              Student / Officer Sign In
            </button>
            <button type="button" onClick={() => onNavigate("/officer-demo")} className="font-semibold text-emerald-700 hover:text-emerald-800 dark:text-emerald-400">
              Placement Officer Demo Access
            </button>
            <button type="button" onClick={() => onNavigate("/officer-invite")} className="hover:text-indigo-600 dark:hover:text-indigo-400">
              First-Time Institutional Officer Activation
            </button>
            <button type="button" onClick={() => onNavigate("/forgot-password")} className="hover:text-indigo-600 dark:hover:text-indigo-400">
              Reset Password
            </button>
          </div>
          <p className="text-xs text-slate-500">
            © {new Date().getFullYear()} PlacementPilot. Secure RBAC · Deterministic Eligibility.
          </p>
        </div>
      </footer>
    </div>
  );
}
