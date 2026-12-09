// "Customer view" for the demo: file a complaint as the bank's app would.
// The browser never holds the bank API key: the dev proxy adds it (vite.config.ts).
// One Idempotency-Key per complaint, kept until it succeeds, so a double click or a
// retry after a network error can never create two cases.
import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, ApiError, type ComplaintAccepted } from "../api/client";

export function FileComplaint() {
  const [customerId, setCustomerId] = useState("201");
  const [txnRef, setTxnRef] = useState("");
  const [text, setText] = useState("");
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [accepted, setAccepted] = useState<ComplaintAccepted | null>(null);

  const file = useMutation({
    mutationFn: () =>
      api.fileComplaint({ customer_id: Number(customerId), text, txn_ref: txnRef.trim() || null }, key),
    onSuccess: (result) => setAccepted(result),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!file.isPending) file.mutate();
  }

  function another() {
    setAccepted(null);
    setText("");
    setTxnRef("");
    setKey(crypto.randomUUID());
    file.reset();
  }

  if (accepted) {
    return (
      <div className="mx-auto max-w-xl card !p-7">
        <h1 className="font-serif text-3xl">Complaint received</h1>
        <p className="mt-2 text-sm">Your reference is <span className="font-mono font-semibold">{accepted.case_id}</span>.
          {accepted.duplicate_request && " (We already had this complaint.)"}</p>
        <div className="mt-4 flex gap-3 text-sm">
          <Link to="/my" className="font-semibold text-blue-900 underline">Track it</Link>
          <Link to={`/cases/${accepted.case_id}`} className="text-muted underline">Staff view (demo)</Link>
          <button onClick={another} className="text-slate-700 underline">File another</button>
        </div>
      </div>
    );
  }

  const error = file.error instanceof ApiError ? file.error : null;
  return (
    <div className="mx-auto max-w-xl">
      <h1 className="font-serif text-3xl">File a complaint</h1>
      <p role="note" className="mb-3 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm font-semibold text-amber-900">
        Demo - don&apos;t enter real data. Everything here is simulated and can be seen by other visitors.
      </p>
      <p className="mb-4 text-sm text-muted">Tell us what went wrong. Never share your PIN, OTP or password. Demo: customer 201.</p>
      <form onSubmit={submit} className="card space-y-4 !p-6">
        <div className="grid grid-cols-2 gap-4">
          <label className="text-sm">Customer ID
            <input className="mt-1 w-full field" inputMode="numeric" pattern="[0-9]+"
                   value={customerId} onChange={(e) => setCustomerId(e.target.value)} required />
          </label>
          <label className="text-sm">Transaction ref (optional)
            <input className="mt-1 w-full field font-mono" value={txnRef}
                   onChange={(e) => setTxnRef(e.target.value)} maxLength={40} pattern="[A-Za-z0-9\-]*" />
          </label>
        </div>
        <label className="block text-sm">What went wrong?
          <textarea className="mt-1 h-40 w-full field" value={text}
                    onChange={(e) => setText(e.target.value)} minLength={10} maxLength={10000} required />
        </label>
        {error && (
          <p role="alert" className="text-sm text-rose-700">
            {error.status === 409 ? "This complaint was already sent with different details."
              : error.status === 429 ? "The demo has reached its limit for now. Please try again later."
              : `Could not send (${error.status}).`}
          </p>
        )}
        <button className="btn-dark" disabled={file.isPending}>
          {file.isPending ? "Sending…" : "Send complaint"}
        </button>
      </form>
    </div>
  );
}
