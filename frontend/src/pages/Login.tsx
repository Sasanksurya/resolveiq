import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { ApiError } from "../api/client";
import { useAuth } from "../auth";

export function Login() {
  const { session, login } = useAuth();
  const navigate = useNavigate();
  const from = (useLocation().state as { from?: string } | null)?.from ?? "/cases";
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // A login published on purpose for visitors of the hosted demo (not a secret).
  const demoUser: string | undefined = import.meta.env.VITE_DEMO_ANALYST_USERNAME;
  const demoPassword: string | undefined = import.meta.env.VITE_DEMO_ANALYST_PASSWORD;

  if (session) return <Navigate to={from} replace />;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
      navigate(from, { replace: true });
    } catch (err) {
      const status = err instanceof ApiError ? err.status : 0;
      setError(status === 429 ? "Too many attempts. Wait a minute."
        : status === 401 ? "Wrong username or password."
        : "Could not reach the server. Try again in a moment.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto mt-24 max-w-sm px-4">
      <h1 className="mb-1 font-serif text-4xl">ResolveIQ</h1>
      <p className="mb-6 text-sm text-slate-500">Analyst console. Simulated bank data only.</p>
      {demoUser && demoPassword && (
        <div className="card mb-4 text-sm">
          <p className="font-semibold">Just visiting? Use the demo analyst login</p>
          <p className="mt-1">Username <span className="font-mono">{demoUser}</span> · Password <span className="font-mono">{demoPassword}</span></p>
          <button type="button" className="mt-2 font-semibold text-blue-900 underline"
                  onClick={() => { setUsername(demoUser); setPassword(demoPassword); }}>
            Fill it in
          </button>
        </div>
      )}
      <form onSubmit={submit} className="card space-y-4 !p-6">
        <label className="block text-sm">
          Username
          <input className="mt-1 w-full field" value={username}
                 onChange={(e) => setUsername(e.target.value)} autoComplete="username" required />
        </label>
        <label className="block text-sm">
          Password
          <input className="mt-1 w-full field" type="password" value={password}
                 onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
        </label>
        {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
        <button className="btn-dark w-full" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </main>
  );
}
