// Display helpers. They rearrange the TEXT the API sent: money is never parsed,
// added or rounded here.

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Indian digit grouping by string slicing: "1234567.50" -> "₹12,34,567.50". */
export function rupees(amount: string | null | undefined): string {
  if (amount == null) return "—";
  const [whole, paise] = amount.split(".");
  const head = whole.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",");
  const grouped = head ? `${head},${whole.slice(-3)}` : whole;
  return `₹${grouped}${paise === undefined ? "" : `.${paise}`}`;
}

/** "2026-11-14" -> "14-Nov-2026". */
export function day(iso: string | null | undefined): string {
  const m = iso?.match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[3]}-${MONTHS[parseInt(m[2], 10) - 1]}-${m[1]}` : "—";
}

/** Age of a timestamp, e.g. "3h" or "2d" (time arithmetic, never money). */
export function age(iso: string, now: number = Date.now()): string {
  const minutes = Math.max(0, Math.floor((now - new Date(iso).getTime()) / 60000));
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours}h` : `${Math.floor(hours / 24)}d`;
}

export function label(text: string | null | undefined): string {
  return text ? text.replaceAll("_", " ").toLowerCase() : "—";
}

/** "ATM_DEBIT_CARD" -> "ATM debit card". */
export function title(text: string | null | undefined): string {
  const words = label(text).replace(/\b(atm|upi|rbi)\b/g, (w) => w.toUpperCase());
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The RBI TAT clock: whole days until (positive) or past (negative) a date. */
export function daysUntil(iso: string, now: Date = new Date()): number {
  const today = new Date(now.getTime() + 330 * 60000).toISOString().slice(0, 10); // IST
  return (Date.parse(iso) - Date.parse(today)) / 86_400_000; // both are midnights: a whole number
}

export function downloadCsv(name: string, rows: string[][]): void {
  const cell = (v: string) => `"${(/^[=+\-@]/.test(v) ? `'${v}` : v).replaceAll('"', '""')}"`;
  const blob = new Blob([rows.map((r) => r.map(cell).join(",")).join("\r\n")], { type: "text/csv" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  URL.revokeObjectURL(link.href);
}
