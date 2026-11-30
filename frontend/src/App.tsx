import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Navigate, NavLink, Outlet, Route, Routes } from "react-router-dom";
import { AuthProvider, RequireAuth, useAuth } from "./auth";
import { CaseDetail } from "./pages/CaseDetail";
import { Cases } from "./pages/Cases";
import { FileComplaint } from "./pages/FileComplaint";
import { Login } from "./pages/Login";
import { MyComplaints } from "./pages/MyComplaints";

function Layout() {
  const { session, logout } = useAuth();
  const link = ({ isActive }: { isActive: boolean }) => `px-2 py-1 rounded ${isActive ? "bg-slate-800" : "hover:bg-slate-800"}`;
  return (
    <div className="min-h-screen">
      <header className="bg-slate-900 text-slate-100">
        <nav className="mx-auto flex max-w-7xl flex-wrap items-center gap-2 px-4 py-2 text-sm">
          <span className="mr-4 font-semibold">ResolveIQ</span>
          <NavLink to="/cases" className={link}>Cases</NavLink>
          <NavLink to="/file" className={link}>File a complaint (customer view)</NavLink>
          <NavLink to="/my" className={link}>My complaints (customer view)</NavLink>
          <span className="ml-auto text-slate-400">{session ? `${session.username} · ${session.role}` : ""}</span>
          {session && <button onClick={logout} className="rounded px-2 py-1 hover:bg-slate-800">Sign out</button>}
        </nav>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-6"><Outlet /></main>
    </div>
  );
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<Layout />}>
        <Route path="/file" element={<FileComplaint />} />
        <Route path="/my" element={<MyComplaints />} />
        <Route path="/cases" element={<RequireAuth><Cases /></RequireAuth>} />
        <Route path="/cases/:caseId" element={<RequireAuth><CaseDetail /></RequireAuth>} />
      </Route>
      <Route path="*" element={<Navigate to="/cases" replace />} />
    </Routes>
  );
}

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: 1 }, mutations: { retry: false } } }));
  return (
    <QueryClientProvider client={client}>
      <AuthProvider>{children}</AuthProvider>
    </QueryClientProvider>
  );
}
