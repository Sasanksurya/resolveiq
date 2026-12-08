// The complaint helper's rules: what each complaint type needs, how fields are checked,
// and the plain text that is sent to the intake endpoint.
//
// Everything typed is untrusted. It is length-limited, stripped of invisible control
// characters and only ever shown as text. Amounts stay strings: nothing here does money
// or date maths. This file must not log or store any of it.
import type { ComplaintIn } from "../api/client";

export type TypeId = "upi" | "atm" | "card" | "min_balance" | "loan_fee" | "other";

export type ComplaintType = {
  id: TypeId;
  name: string;
  /** First line of the complaint. The wording matches the pipeline's keyword hints. */
  summary: string;
  channel: string;
  needsRef: boolean;
  needsAmount: boolean;
  evidence: string[];
};

export const TYPES: ComplaintType[] = [
  { id: "upi", name: "UPI: money debited but not credited", channel: "UPI", needsRef: true, needsAmount: true,
    summary: "My UPI payment was debited from my account but not credited to the receiver.",
    evidence: ["Transaction ID (UPI reference number)", "Date of the payment", "Amount debited"] },
  { id: "atm", name: "ATM: account debited, no cash", channel: "ATM", needsRef: true, needsAmount: true,
    summary: "My account was debited for an ATM withdrawal but the cash was not dispensed.",
    evidence: ["Transaction ID from the ATM slip or statement", "Date of the withdrawal", "Amount debited", "ATM location"] },
  { id: "card", name: "Card: charged twice", channel: "Card", needsRef: true, needsAmount: true,
    summary: "My card was charged twice for one purchase.",
    evidence: ["Transaction ID of the extra charge", "Date of the purchase", "Amount of one charge", "Shop or website name"] },
  { id: "min_balance", name: "Wrong minimum balance charge", channel: "Branch", needsRef: false, needsAmount: true,
    summary: "I was wrongly charged a minimum balance charge.",
    evidence: ["Date the charge appeared", "Amount of the charge", "Transaction ID, if your statement shows one"] },
  { id: "loan_fee", name: "Loan fee that was not disclosed", channel: "Branch", needsRef: false, needsAmount: true,
    summary: "A fee was charged on my loan that was not disclosed to me.",
    evidence: ["Date the fee was charged", "Amount of the fee", "What your loan papers or key fact statement say"] },
  { id: "other", name: "Something else", channel: "Branch", needsRef: false, needsAmount: false,
    summary: "I have a complaint about my bank account or service.",
    evidence: ["Date it happened", "Amount, if money is involved", "Any reference number you were given"] },
];

export const CHANNELS = ["UPI", "ATM", "Card", "Net banking", "Mobile app", "Branch"];

export const LIMITS = { customerId: 9, amount: 14, txnRef: 40, descriptionMin: 10, description: 2000 };

export type Fields = {
  customerId: string;
  type: TypeId | "";
  date: string; // yyyy-mm-dd, from the date input
  amount: string;
  channel: string;
  txnRef: string;
  description: string;
};

export const EMPTY: Fields = { customerId: "", type: "", date: "", amount: "", channel: "", txnRef: "", description: "" };

export type Errors = Partial<Record<keyof Fields, string>>;

export function typeOf(id: Fields["type"]): ComplaintType | undefined {
  return TYPES.find((t) => t.id === id);
}

/** Removes control and text-direction characters; keeps new lines and tabs. */
export function clean(text: string): string {
  return text.replace(/\r\n?/g, "\n").replace(/[\u0000-\u0008\u000B-\u001F\u007F-\u009F‎‏‪-‮⁦-⁩]/g, "").trim();
}

export function today(now = new Date()): string {
  const two = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
}

const plainAmount = (amount: string) => amount.replace(/[,\s]/g, "");

export function checkType(f: Fields): Errors {
  const errors: Errors = {};
  if (!/^[1-9]\d{0,8}$/.test(f.customerId.trim())) errors.customerId = "Enter the customer ID (digits only).";
  if (!typeOf(f.type)) errors.type = "Choose what the complaint is about.";
  return errors;
}

export function checkDetails(f: Fields, now = new Date()): Errors {
  const errors: Errors = {};
  const type = typeOf(f.type);
  const amount = plainAmount(f.amount);
  const ref = f.txnRef.trim();
  if (!f.date) errors.date = "Enter the date it happened.";
  else if (f.date > today(now)) errors.date = "The date cannot be in the future.";
  else if (f.date < "2000-01-01") errors.date = "Check the year.";
  if (!amount) {
    if (type?.needsAmount) errors.amount = "Enter the amount.";
  } else if (!/^\d{1,9}(\.\d{1,2})?$/.test(amount) || !/[1-9]/.test(amount)) {
    errors.amount = "Enter an amount in rupees, for example 1250 or 1250.50.";
  }
  if (!CHANNELS.includes(f.channel)) errors.channel = "Choose the channel.";
  if (!ref) {
    if (type?.needsRef) errors.txnRef = "Enter the transaction ID. It is on your statement or payment app.";
  } else if (ref.length > LIMITS.txnRef || !/^[A-Za-z0-9-]+$/.test(ref)) {
    errors.txnRef = "Use only letters, digits and hyphens (up to 40).";
  }
  return errors;
}

export function checkDescription(f: Fields): Errors {
  const length = clean(f.description).length;
  if (length < LIMITS.descriptionMin) return { description: `Describe what happened in at least ${LIMITS.descriptionMin} characters.` };
  if (length > LIMITS.description) return { description: `Keep it under ${LIMITS.description} characters.` };
  return {};
}

/** The request body for POST /v1/complaints. Call only after all three checks pass. */
export function compose(f: Fields): ComplaintIn {
  const amount = plainAmount(f.amount);
  const ref = f.txnRef.trim();
  const facts = [
    typeOf(f.type)!.summary,
    `Date: ${f.date.split("-").reverse().join("/")}`,
    amount && `Amount: Rs. ${amount}`,
    `Channel: ${f.channel}`,
    ref && `Transaction ID: ${ref}`,
  ].filter(Boolean);
  const text = [...facts, "", "Description:", clean(f.description)].join("\n");
  return { customer_id: Number(f.customerId.trim()), text, txn_ref: ref || null };
}
