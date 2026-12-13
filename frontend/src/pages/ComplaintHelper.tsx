// Guided complaint helper: type -> transaction details -> description -> preview -> case ID.
// For a bank officer, or a customer sitting with them; no login. It files through the same
// intake proxy as "File a complaint", so the browser never holds the bank API key.
// What is typed lives only in this component: not in the URL, storage or any log.
import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, ApiError, type ComplaintAccepted, type ComplaintIn } from "../api/client";
import {
  CHANNELS, checkDescription, checkDetails, checkType, compose, EMPTY, LIMITS, today, typeOf, TYPES,
  type Errors, type Fields,
} from "../lib/complaint";

const STEPS = ["What happened", "Details", "Description", "Preview"];
const CHECKS = [checkType, checkDetails, checkDescription];

function sendError(error: unknown): string {
  if (!(error instanceof ApiError)) return "Could not reach the server. Your answers are still here: try again.";
  if (error.status === 0) return "The server did not answer in time. Press Submit again: it will not create a second case.";
  // The hosted demo's daily cap says so in its own words.
  if (error.status === 429 && String(error.detail).includes("daily limit")) return `Not sent: ${error.detail}.`;
  if (error.status === 429) return "Too many complaints were sent just now. Wait a minute, then press Submit again.";
  return `Could not send the complaint (${error.status}). Your answers are still here: try again.`;
}

export function ComplaintHelper() {
  const [fields, setFields] = useState<Fields>(EMPTY);
  const [step, setStep] = useState(0);
  const [errors, setErrors] = useState<Errors>({});
  const [accepted, setAccepted] = useState<ComplaintAccepted | null>(null);
  const sent = useRef({ body: "", key: "" });
  const heading = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false);

  const submit = useMutation({
    mutationFn: ({ body, key }: { body: ComplaintIn; key: string }) => api.fileComplaint(body, key),
    onSuccess: setAccepted,
  });

  // Move keyboard and screen-reader focus to the new step's title.
  useEffect(() => {
    if (moved.current) heading.current?.focus();
    moved.current = true;
  }, [step, accepted]);

  function set(name: keyof Fields, value: string) {
    setFields((f) => ({ ...f, [name]: value, ...(name === "type" ? { channel: typeOf(value as Fields["type"])?.channel ?? "" } : {}) }));
    setErrors((e) => ({ ...e, [name]: undefined }));
  }

  function go(to: number) {
    setErrors({});
    submit.reset();
    setStep(to);
  }

  function next(event: FormEvent) {
    event.preventDefault();
    if (step < CHECKS.length) {
      const found = CHECKS[step](fields);
      if (Object.keys(found).length) return setErrors(found);
      return go(step + 1);
    }
    if (submit.isPending) return;
    // Same complaint -> same Idempotency-Key, so a retry cannot create a second case.
    const body = compose(fields);
    const json = JSON.stringify(body);
    if (sent.current.body !== json) sent.current = { body: json, key: crypto.randomUUID() };
    submit.mutate({ body, key: sent.current.key });
  }

  function another() {
    setFields(EMPTY);
    sent.current = { body: "", key: "" };
    setAccepted(null);
    go(0);
  }

  if (accepted) {
    return (
      <div className="card !p-7">
        <h1 ref={heading} tabIndex={-1} className="font-serif text-3xl outline-none">Complaint registered</h1>
        <p className="lab mt-4">Case ID</p>
        <p data-testid="case-id" className="font-serif text-5xl">{accepted.case_id}</p>
        {accepted.duplicate_request && <p className="mt-1 text-sm text-muted">We already had this complaint, so no new case was created.</p>}
        <p className="mt-3 text-sm">Write down this case ID and keep your evidence. An officer will review the complaint before any reply is final.</p>
        <div className="mt-5 flex flex-wrap items-center gap-3 text-sm">
          <button onClick={another} className="btn-dark">Start another complaint</button>
          <Link to="/my" className="font-semibold text-blue-900 underline">Track complaints</Link>
          <Link to={`/cases/${encodeURIComponent(accepted.case_id)}`} className="text-muted underline">Staff view</Link>
        </div>
      </div>
    );
  }

  const type = typeOf(fields.type);
  return (
    <div>
      <h1 className="font-serif text-3xl">Complaint helper</h1>
      <p className="mb-4 text-sm text-muted">Fill this in with the customer. Never type a PIN, OTP, password or full card number.</p>
      <ol aria-label="steps" className="mb-4 grid grid-cols-4 gap-2 text-xs">
        {STEPS.map((name, i) => (
          <li key={name} aria-current={i === step ? "step" : undefined}>
            <span className={`block h-1.5 rounded-full ${i <= step ? "bg-gold" : "bg-[#cbd3e0]"}`} />
            <span className={`mt-1 block ${i === step ? "font-semibold" : "text-muted"}`}>{i + 1}. {name}</span>
          </li>
        ))}
      </ol>
      <form onSubmit={next} noValidate autoComplete="off" className="card space-y-4 !p-6">
        <h2 ref={heading} tabIndex={-1} className="font-serif text-2xl outline-none">{STEPS[step]}</h2>
        {step === 0 && <TypeStep fields={fields} errors={errors} set={set} />}
        {step === 1 && <DetailsStep fields={fields} errors={errors} set={set} />}
        {step === 2 && (
          <Field id="description" label="What happened, in your own words" error={errors.description}
                 hint={`${fields.description.length} of ${LIMITS.description} characters`}>
            {(a11y) => (
              <textarea {...a11y} className="h-40 w-full field" value={fields.description} maxLength={LIMITS.description}
                        onChange={(e) => set("description", e.target.value)} />
            )}
          </Field>
        )}
        {step < 3 && step > 0 && type && <Evidence items={type.evidence} />}
        {step === 3 && <Preview fields={fields} />}
        {submit.isError && <p role="alert" className="text-sm text-rose-700">{sendError(submit.error)}</p>}
        <div className="flex justify-between gap-3">
          {step > 0
            ? <button type="button" className="btn" disabled={submit.isPending} onClick={() => go(step - 1)}>Back</button>
            : <span />}
          <button className="btn-dark" disabled={submit.isPending}>
            {step < 3 ? "Continue" : submit.isPending ? "Submitting…" : "Submit complaint"}
          </button>
        </div>
      </form>
    </div>
  );
}

type StepProps = { fields: Fields; errors: Errors; set: (name: keyof Fields, value: string) => void };

type A11y = { id: string; "aria-invalid": boolean; "aria-describedby": string | undefined };

function Field({ id, label, error, hint, children }: {
  id: string; label: string; error?: string; hint?: string; children: (a11y: A11y) => ReactNode;
}) {
  const describedBy = [error && `${id}-error`, hint && `${id}-hint`].filter(Boolean).join(" ") || undefined;
  return (
    <div className="text-sm">
      <label htmlFor={id} className="mb-1 block font-medium">{label}</label>
      {children({ id, "aria-invalid": Boolean(error), "aria-describedby": describedBy })}
      {hint && <p id={`${id}-hint`} className="mt-1 text-xs text-muted">{hint}</p>}
      {error && <p id={`${id}-error`} role="alert" className="mt-1 text-xs text-rose-700">{error}</p>}
    </div>
  );
}

function Evidence({ items }: { items: string[] }) {
  return (
    <aside aria-label="evidence needed" className="rounded-xl bg-[#fbf4e2] px-4 py-3 text-sm">
      <p className="lab">Evidence to keep ready</p>
      <ul className="mt-1 list-disc pl-5">{items.map((item) => <li key={item}>{item}</li>)}</ul>
    </aside>
  );
}

function TypeStep({ fields, errors, set }: StepProps) {
  const type = typeOf(fields.type);
  return (
    <>
      <Field id="customerId" label="Customer ID" error={errors.customerId} hint="From the customer's passbook or the bank system. Demo: 201.">
        {(a11y) => (
          <input {...a11y} className="w-48 field" inputMode="numeric" maxLength={LIMITS.customerId}
                 value={fields.customerId} onChange={(e) => set("customerId", e.target.value)} />
        )}
      </Field>
      <fieldset className="text-sm" aria-describedby={errors.type ? "type-error" : undefined}>
        <legend className="mb-1 font-medium">Complaint type</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          {TYPES.map((t) => (
            <label key={t.id} className={`flex cursor-pointer gap-2 rounded-xl border px-3 py-2 ${fields.type === t.id ? "border-rail bg-[#f7f9fc]" : "border-[#cbd3e0]"}`}>
              <input type="radio" name="type" checked={fields.type === t.id} onChange={() => set("type", t.id)} />
              {t.name}
            </label>
          ))}
        </div>
        {errors.type && <p id="type-error" role="alert" className="mt-1 text-xs text-rose-700">{errors.type}</p>}
      </fieldset>
      {type && <Evidence items={type.evidence} />}
    </>
  );
}

function DetailsStep({ fields, errors, set }: StepProps) {
  const type = typeOf(fields.type)!;
  const optional = (needed: boolean) => (needed ? "" : " (optional)");
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <Field id="date" label="Date it happened" error={errors.date}>
        {(a11y) => <input {...a11y} type="date" className="w-full field" max={today()} value={fields.date} onChange={(e) => set("date", e.target.value)} />}
      </Field>
      <Field id="amount" label={`Amount in rupees${optional(type.needsAmount)}`} error={errors.amount}>
        {(a11y) => <input {...a11y} className="w-full field" inputMode="decimal" maxLength={LIMITS.amount} value={fields.amount} onChange={(e) => set("amount", e.target.value)} />}
      </Field>
      <Field id="channel" label="Channel" error={errors.channel}>
        {(a11y) => (
          <select {...a11y} className="w-full field" value={fields.channel} onChange={(e) => set("channel", e.target.value)}>
            {CHANNELS.map((c) => <option key={c}>{c}</option>)}
          </select>
        )}
      </Field>
      <Field id="txnRef" label={`Transaction ID${optional(type.needsRef)}`} error={errors.txnRef}>
        {(a11y) => <input {...a11y} className="w-full field font-mono" maxLength={LIMITS.txnRef} value={fields.txnRef} onChange={(e) => set("txnRef", e.target.value)} />}
      </Field>
    </div>
  );
}

function Preview({ fields }: { fields: Fields }) {
  const body = compose(fields);
  return (
    <>
      <p className="text-sm text-muted">Check this with the customer. Use Back to change anything.</p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted">Customer ID</dt><dd>{body.customer_id}</dd>
        <dt className="text-muted">Complaint type</dt><dd>{typeOf(fields.type)!.name}</dd>
      </dl>
      <div>
        <p className="lab mb-1">Complaint as it will be sent</p>
        <p data-testid="preview-text" className="whitespace-pre-wrap break-words rounded-xl bg-[#f7f9fc] px-4 py-3 text-sm">{body.text}</p>
      </div>
    </>
  );
}
