// The dark hero card: status, case id, RBI deadline, the gold total and the pipeline tracker.
import type { CaseDetail } from "../api/client";
import { day, daysUntil, rupees, title } from "../lib/format";
import { outcome, pipelineSteps, type Outcome, type StepState } from "../lib/pipeline";

const TONE: Record<Outcome["tone"], string> = {
  good: "bg-[#3a2e12] text-goldsoft",
  warn: "bg-[#3b2608] text-amber-200",
  bad: "bg-[#3d1318] text-rose-200",
  idle: "bg-[#1e2c49] text-[#c9d3e6]",
};

const DOT: Record<StepState, string> = {
  ok: "bg-emerald-500 text-[#04231a]",
  warn: "bg-amber-500 text-[#2a1600]",
  bad: "bg-red-500 text-white",
  cur: "border-2 border-gold shadow-[0_0_0_4px_#2a2410]",
  off: "border-2 border-[#3a4a6b] text-dim",
};
const GLYPH: Record<StepState, string> = { ok: "✓", warn: "!", bad: "✕", cur: "", off: "" };
const STATE_WORD: Record<StepState, string> = { ok: "passed", warn: "flagged", bad: "stopped", cur: "waiting", off: "not reached" };

export function Hero({ c }: { c: CaseDetail }) {
  const o = outcome(c);
  const total = c.draft?.facts?.total ?? c.amount;
  const facts = c.draft?.facts;
  return (
    <section className="relative overflow-hidden rounded-[22px] bg-hero px-6 pt-6 pb-5 text-white shadow-[0_16px_40px_rgba(11,18,32,.28)] [print-color-adjust:exact]">
      <div aria-hidden="true" className="absolute -top-14 -right-8 font-serif text-[300px] leading-none text-[#14223f]">R</div>
      <div className="relative flex flex-wrap items-center gap-6">
        <div className="min-w-[260px] flex-1">
          <div className="flex flex-wrap gap-2 text-xs font-semibold">
            <span className={`rounded-full px-3 py-1 ${TONE[o.tone]}`}>{o.text}</span>
            {c.rbi_category && <span className="rounded-full bg-[#1e2c49] px-3 py-1 text-[#c9d3e6]">{title(c.rbi_category)}</span>}
            {c.urgency === "high" && <span className="rounded-full bg-[#3d1318] px-3 py-1 text-rose-200">High urgency</span>}
          </div>
          <h1 className="mt-3.5 font-serif text-5xl leading-none">{c.case_id}</h1>
          <p className="mt-2 text-[15px] text-[#c2ccde]">{title(c.mistake_type ?? c.classification?.claimed_issue ?? "complaint")}</p>
          <div className="mt-2.5 flex flex-wrap gap-4 text-[13px] text-dim">
            <span>{c.source_client}</span><span>Received {day(c.created_at)}</span><span>Customer {c.customer_id}</span>
          </div>
        </div>
        {c.rbi_deadline && <Deadline deadline={c.rbi_deadline} delay={c.delay_days ?? 0} tat={c.verified?.tat_days} />}
        <div className="text-right">
          <div className="text-[11px] font-semibold uppercase tracking-[.09em] text-dim">Total to credit</div>
          <div data-testid="hero-total" className="font-serif text-[58px] leading-tight text-goldsoft">{rupees(total)}</div>
          {facts && <div className="text-[13px] text-[#c2ccde]">{rupees(facts.refund)} refund + {rupees(facts.compensation)} compensation</div>}
          <div className="mt-0.5 text-xs text-dim">Computed by code · never by AI</div>
        </div>
      </div>
      <ol aria-label="pipeline" className="relative mt-6 grid grid-cols-4 gap-y-3 border-t border-line pt-4 text-center text-xs md:grid-cols-7">
        {pipelineSteps(c).map((s, i) => (
          <li key={s.name} data-state={s.state}>
            <span className={`mx-auto flex size-[22px] items-center justify-center rounded-full text-xs font-bold ${DOT[s.state]}`} aria-hidden="true">
              {GLYPH[s.state] || (s.state === "off" ? i + 1 : "")}
            </span>
            <div className="mt-1.5 font-semibold">{s.name}<span className="sr-only">: {STATE_WORD[s.state]}</span></div>
            <div className={`px-1 text-[11px] ${s.state === "bad" ? "text-rose-300" : s.state === "warn" || s.state === "cur" ? "text-goldsoft" : "text-dim"}`}>{s.note}</div>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Deadline({ deadline, delay, tat }: { deadline: string; delay: number; tat?: number | null }) {
  const left = daysUntil(deadline);
  const overdue = delay > 0;
  const text = overdue ? `${delay}d` : `${Math.max(0, left)}d`;
  const colour = overdue ? "#F87171" : "#E3B85C";
  return (
    <div className="flex items-center gap-3">
      <svg width="88" height="88" viewBox="0 0 88 88" role="img" aria-label={overdue ? `RBI deadline overdue by ${delay} days` : `RBI deadline in ${text}`}>
        <circle cx="44" cy="44" r="38" fill="none" stroke="#24324F" strokeWidth="8" />
        <circle cx="44" cy="44" r="38" fill="none" stroke={colour} strokeWidth="8" />
        <text x="44" y="46" textAnchor="middle" fill="#fff" fontWeight="700" fontSize="22">{text}</text>
        <text x="44" y="61" textAnchor="middle" fill={overdue ? "#FDA4AF" : "#F2D18B"} fontSize="9" fontWeight="600">{overdue ? "OVERDUE" : "LEFT"}</text>
      </svg>
      <div className="text-xs leading-normal text-dim">
        RBI deadline<br /><span className="font-semibold text-white">{day(deadline)}</span><br />{tat != null && `T + ${tat} day${tat === 1 ? "" : "s"}`}
      </div>
    </div>
  );
}
