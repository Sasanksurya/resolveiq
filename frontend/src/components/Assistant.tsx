// The case assistant panel. Read-only: it answers and cites, and cannot change the case.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, type AssistantReply } from "../api/client";
import { useAuth } from "../auth";

const CHIPS = [
  ["summary", "Summarise"],
  ["compensation", "Why this compensation?"],
  ["similar", "Similar cases"],
  ["Rewrite the draft reply in simpler words", "Simpler reply"],
] as const;

type Turn = { question: string; reply?: AssistantReply; error?: string };

export function Assistant({ caseId }: { caseId: string }) {
  const { session } = useAuth();
  const queryClient = useQueryClient();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState("");

  const ask = useMutation({
    mutationFn: ({ question }: { question: string; shown: string }) => api.ask(session!.token, caseId, question),
    onMutate: ({ shown }) => setTurns((t) => [...t, { question: shown }]),
    onSuccess: (reply) => {
      setTurns((t) => [...t.slice(0, -1), { ...t[t.length - 1], reply }]);
      queryClient.invalidateQueries({ queryKey: ["case", caseId] }); // the question is in the audit trail
    },
    onError: (error) => setTurns((t) => [...t.slice(0, -1), { ...t[t.length - 1], error: error.message }]),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    const question = text.trim();
    if (question.length < 3 || ask.isPending) return;
    ask.mutate({ question, shown: question });
    setText("");
  }

  return (
    <section aria-label="case assistant" className="overflow-hidden rounded-[22px] bg-rail text-white shadow-[0_16px_40px_rgba(11,18,32,.28)]">
      <div className="border-b border-[#1c2740] px-5 pt-4 pb-3.5">
        <div className="flex items-center gap-2.5">
          <span className="flex size-9 items-center justify-center rounded-[11px] bg-gold text-[13px] font-bold text-rail">AI</span>
          <div>
            <h2 className="font-serif text-[23px] leading-none">Case assistant</h2>
            <div className="mt-1 text-xs text-dim"><span className="mr-1.5 inline-block size-[7px] rounded-full bg-emerald-500" />Read-only · cites sources</div>
          </div>
        </div>
        <div className="mt-3.5 flex flex-wrap gap-1.5">
          {CHIPS.map(([question, shown]) => (
            <button key={shown} disabled={ask.isPending} onClick={() => ask.mutate({ question, shown })}
                    className="rounded-full border border-[#273450] bg-[#121b2e] px-2.5 py-1.5 text-xs text-[#d5dcea] disabled:opacity-50">{shown}</button>
          ))}
        </div>
      </div>
      <div aria-live="polite" className="flex max-h-96 flex-col gap-3 overflow-y-auto px-5 py-4 text-[13px] leading-relaxed">
        {turns.length === 0 && <p className="text-dim">Pick a question above or type your own.</p>}
        {turns.map((t, i) => (
          <div key={i} className="contents">
            <p className="max-w-[85%] self-end rounded-[14px_14px_4px_14px] bg-gold px-3 py-2 font-medium text-rail">{t.question}</p>
            <div className={`max-w-[94%] rounded-[14px_14px_14px_4px] border px-3 py-2.5 ${t.reply?.refused || t.error ? "border-[#5c4a16] bg-[#2a2410] text-[#fce7a8]" : "border-[#22304b] bg-[#121b2e] text-[#d5dcea]"}`}>
              {t.error ?? t.reply?.answer ?? "Thinking…"}
              {t.reply && t.reply.sources && t.reply.sources.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {t.reply.sources.map((s) => <span key={s} className="rounded-full border border-[#273450] px-2 py-0.5 text-[11px] text-[#a5b1c7]">{s}</span>)}
                </div>
              )}
            </div>
          </div>
        ))}
      </div>
      <form onSubmit={submit} className="border-t border-[#1c2740] px-5 pt-3.5 pb-4">
        <div className="flex gap-2">
          <input aria-label="Ask the assistant" placeholder="Ask about this case…" value={text} maxLength={300}
                 onChange={(e) => setText(e.target.value)}
                 className="min-w-0 flex-1 rounded-xl border border-[#273450] bg-[#121b2e] px-3.5 py-2.5 text-[13px] text-white" />
          <button aria-label="Send" disabled={ask.isPending} className="w-11 rounded-xl bg-gold text-rail disabled:opacity-50">→</button>
        </div>
        <p className="mt-2 text-[11px] text-dim">Personal data is masked first · every question is saved to the audit trail</p>
      </form>
    </section>
  );
}
