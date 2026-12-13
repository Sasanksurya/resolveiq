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
      <main className="mx-auto w-full max-w-3xl px-4 py-8">
        <p role="note" className="mb-4 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm font-semibold text-amber-900">
          Demo - don&apos;t enter real data. Everything here is simulated and can be seen by other visitors.
        </p>
        <Outlet />
      </main>
      <footer className="mx-auto mt-auto w-full max-w-3xl px-4 py-4 text-xs text-muted">
        Demonstration with simulated bank data. If you are not satisfied with your bank's reply, or it has not replied
        within 30 days (longer where RBI, NPCI or card network rules allow more time), you may complain to the RBI
        Ombudsman at cms.rbi.org.in within 90 days of that period ending or of the bank's last message, whichever is later.
      </footer>
    </div>
  );
}
