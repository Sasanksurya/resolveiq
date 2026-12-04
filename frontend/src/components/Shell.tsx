// Console frame: the dark rail and the top bar with the day's counts and search.
import { useQuery } from "@tanstack/react-query";
import type { FormEvent } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth";
import { Stat } from "./ui";

const ICONS = {
  overview: "M3 3h7v9H3zM14 3h7v5h-7zM14 12h7v9h-7zM3 16h7v5H3z",
  queue: "M4 6h16M4 12h16M4 18h10",
  escalate: "M12 20V6M6 12l6-6 6 6",
  mis: "M4 20V10M10 20V4M16 20v-7M22 20H2",
  quality: "M3 12h4l3-7 4 14 3-7h4",
  customer: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c1-4 4-6 8-6s7 2 8 6",
  out: "M9 4H5v16h4M15 8l4 4-4 4M19 12H9",
};

const LINKS = [
  ["/dashboard", "Overview", ICONS.overview],
  ["/cases", "Queue", ICONS.queue],
  ["/escalations", "Escalate", ICONS.escalate],
  ["/mis", "RBI MIS", ICONS.mis],
  ["/quality", "Quality", ICONS.quality],
] as const;

function Icon({ d }: { d: string }) {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
      <path d={d} />
    </svg>
  );
}

const item = "relative flex flex-col items-center gap-1 rounded-xl px-1 py-2.5 text-[10px] font-medium";

export function Shell() {
  const { session, logout } = useAuth();
  return (
    <div className="flex min-h-screen">
      <nav aria-label="main" className="no-print sticky top-0 flex h-screen w-[88px] flex-none flex-col gap-1.5 overflow-y-auto bg-rail px-2.5 py-5">
        <div className="mx-auto mb-5 flex size-[46px] flex-none items-center justify-center rounded-[14px] border border-gold font-serif text-3xl text-gold">R</div>
        {LINKS.map(([to, name, icon]) => (
          <NavLink key={to} to={to} className={({ isActive }) => `${item} ${isActive ? "bg-[#18223a] text-white" : "text-dim hover:text-white"}`}>
            {({ isActive }) => (<>
              {isActive && <span className="absolute -left-2.5 top-3 bottom-3 w-[3px] rounded bg-gold" />}
              <Icon d={icon} />{name}
            </>)}
          </NavLink>
        ))}
        <NavLink to="/my" className={`${item} mt-auto text-dim hover:text-white`}><Icon d={ICONS.customer} />Customer</NavLink>
        {session && <button onClick={logout} className={`${item} text-dim hover:text-white`}><Icon d={ICONS.out} />Sign out</button>}
      </nav>
      <div className="flex min-w-0 flex-1 flex-col gap-[18px] px-4 py-5 sm:px-6">
        {session && <TopBar />}
        <main className="flex flex-col gap-[18px]"><Outlet /></main>
        <footer className="mt-auto flex flex-wrap justify-between gap-2 text-xs text-muted">
          <span>ResolveIQ · AI-assisted, officer-decided</span><span>Simulated bank data for demonstration</span>
        </footer>
      </div>
    </div>
  );
}

function TopBar() {
  const { session } = useAuth();
  const navigate = useNavigate();
  const { data } = useQuery({ queryKey: ["dashboard"], queryFn: () => api.dashboard(session!.token), refetchInterval: 15000 });
  const today = new Date().toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "short", year: "numeric" });

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const q = String(new FormData(event.currentTarget).get("q") ?? "").trim();
    navigate(q ? `/cases?q=${encodeURIComponent(q)}` : "/cases");
  }

  return (
    <header className="no-print flex flex-wrap items-center gap-3">
      <div className="mr-3">
        <div className="lab">{today}</div>
        <div className="font-serif text-[28px] leading-tight">Hello, {session!.username}</div>
      </div>
      {data && (<>
        <Stat value={data.open} name="open" />
        <Stat value={data.breached} name="breached" tone="text-rose-700" />
        <Stat value={data.at_risk} name="at risk" tone="text-amber-700" />
        <Stat value={data.with_checker} name="with checker" />
      </>)}
      <form onSubmit={search} role="search" className="ml-auto w-full max-w-[300px]">
        <input name="q" aria-label="Search" placeholder="Search case, customer, txn ref" className="field w-full" />
      </form>
      <div title={session!.role} className="flex size-[42px] items-center justify-center rounded-full bg-rail text-sm font-bold uppercase text-gold">
        {session!.username.slice(0, 2)}
      </div>
    </header>
  );
}
