import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { AuthProvider, RequireAuth } from "./auth";
import { CustomerShell } from "./components/CustomerShell";
import { Shell } from "./components/Shell";
import { CasePrint } from "./pages/CasePrint";
import { Dashboard } from "./pages/Dashboard";
import { Escalations } from "./pages/Escalations";
import { Mis } from "./pages/Mis";
import { Quality } from "./pages/Quality";
import { CaseDetail } from "./pages/CaseDetail";
import { Cases } from "./pages/Cases";
import { ComplaintHelper } from "./pages/ComplaintHelper";
import { FileComplaint } from "./pages/FileComplaint";
import { Login } from "./pages/Login";
import { MyComplaints } from "./pages/MyComplaints";

const CONSOLE = [
  ["/dashboard", <Dashboard />],
  ["/cases", <Cases />],
  ["/cases/:caseId", <CaseDetail />],
  ["/escalations", <Escalations />],
  ["/mis", <Mis />],
  ["/quality", <Quality />],
] as const;

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<CustomerShell />}>
        <Route path="/file" element={<FileComplaint />} />
        <Route path="/my" element={<MyComplaints />} />
        <Route path="/helper" element={<ComplaintHelper />} />
      </Route>
      <Route element={<Shell />}>
        {CONSOLE.map(([path, page]) => <Route key={path} path={path} element={<RequireAuth>{page}</RequireAuth>} />)}
      </Route>
      <Route path="/cases/:caseId/print" element={<RequireAuth><CasePrint /></RequireAuth>} />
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
