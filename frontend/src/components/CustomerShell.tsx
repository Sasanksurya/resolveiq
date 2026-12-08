// Customer-facing frame: no console rail, plain language, same brand.
import { NavLink, Outlet } from "react-router-dom";

export function CustomerShell() {
  const link = ({ isActive }: { isActive: boolean }) =>
    `rounded-lg px-3 py-1.5 text-[13px] font-medium ${isActive ? "bg-gold text-rail" : "text-[#c9d3e6] hover:text-white"}`;
  return (
    <div className="flex min-h-screen flex-col">
      <header className="bg-rail text-white">
        <nav aria-label="customer" className="mx-auto flex max-w-3xl flex-wrap items-center gap-2 px-4 py-4">
          <span className="mr-auto font-serif text-2xl">ResolveIQ <span className="text-sm text-dim">help centre</span></span>
          <NavLink to="/file" className={link}>File a complaint</NavLink>
          <NavLink to="/my" className={link}>My complaints</NavLink>
          <NavLink to="/helper" className={link}>Complaint helper</NavLink>
          <NavLink to="/cases" className="text-xs text-dim underline">Staff console</NavLink>
        </nav>
      </header>
      <main className="mx-auto w-full max-w-3xl px-4 py-8"><Outlet /></main>
      <footer className="mx-auto mt-auto w-full max-w-3xl px-4 py-4 text-xs text-muted">
        Demonstration with simulated bank data. If your bank has not replied within 30 days, or you are not satisfied,
        you may complain to the RBI Ombudsman at cms.rbi.org.in.
      </footer>
    </div>
  );
}
