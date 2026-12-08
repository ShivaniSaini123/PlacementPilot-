export default function HomePage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-950 px-6">
      <section className="w-full max-w-xl rounded-2xl border border-slate-800 bg-slate-900/70 p-10 text-center shadow-xl">
        <span className="inline-block rounded-full border border-indigo-500/30 bg-indigo-500/10 px-3 py-1 text-xs font-medium tracking-wide text-indigo-300">
          Phase 1 · Project Initialization
        </span>
        <h1 className="mt-5 text-4xl font-bold tracking-tight text-white sm:text-5xl">
          PlacementPilot
        </h1>
        <p className="mt-4 text-base leading-relaxed text-slate-400">
          Agentic AI-powered campus placement operations platform.
        </p>
      </section>
    </main>
  );
}
