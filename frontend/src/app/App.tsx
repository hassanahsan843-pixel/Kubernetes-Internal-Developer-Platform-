import { NavLink, Navigate, Route, Routes, useLocation } from "react-router";
import { useEffect } from "react";
import { Loaded, Problem } from "../components/ui";
import { ApplicationDetails } from "../features/ApplicationDetails";
import { AuditLog } from "../features/AuditLog";
import { Catalog } from "../features/Catalog";
import { Costs } from "../features/Costs";
import { CreateService, CreationProgress } from "../features/CreateService";
import { Dashboard } from "../features/Dashboard";
import { DeploymentDetails, Deployments } from "../features/Deployments";
import { Environments, ResourceExplorer } from "../features/Environments";
import { Infrastructure, InfrastructureRequest, NewInfrastructure } from "../features/Infrastructure";
import { Monitoring, ServiceMonitoring, TracePage } from "../features/Monitoring";
import { IncidentDetails, Incidents, NewIncident } from "../features/Incidents";
import { NewObjective, ObjectiveDetails, Objectives } from "../features/Objectives";
import { Login } from "../features/Login";
import { PipelineRun, Pipelines } from "../features/Pipelines";
import { RegisterApplication } from "../features/RegisterApplication";
import { SecretsPage } from "../features/Secrets";
import { NewException, Security } from "../features/Security";
import { Settings } from "../features/Settings";
import { TeamPage, Teams } from "../features/Teams";
import { Templates } from "../features/Templates";
import type { Me } from "../lib/api";
import { can, signOut, useMe } from "../lib/session";
import { useMutation } from "@tanstack/react-query";

const TITLES: [string, string][] = [
  ["/applications", "Applications"], ["/teams", "Teams"], ["/audit", "Audit log"],
  ["/pipelines", "Pipelines"], ["/deployments", "Deployments"], ["/environments", "Environments"], ["/infrastructure", "Infrastructure"], ["/monitoring", "Monitoring"], ["/objectives", "Objectives"], ["/incidents", "Incidents"], ["/security", "Security"], ["/services", "Resources"], ["/templates", "Templates"], ["/creations", "Create a service"], ["/settings", "Settings"], ["/login", "Sign in"], ["/", "Overview"],
];

export function App() {
  const me = useMe();
  const { pathname } = useLocation();
  useEffect(() => {
    const name = TITLES.find(([path]) => pathname.startsWith(path))![1];
    document.title = `${name} · Developer Platform`;
  }, [pathname]);
  return (
    <Routes>
      <Route path="/login" element={me.data ? <Navigate to="/" replace /> : <Login />} />
      <Route
        path="*"
        element={
          <div className={me.data ? "" : "p-6"}>
            <Loaded query={me}>
              {(person) => (person ? <Shell me={person} /> : <Navigate to="/login" replace />)}
            </Loaded>
          </div>
        }
      />
    </Routes>
  );
}

function Shell({ me }: { me: Me }) {
  const leave = useMutation({ mutationFn: signOut });
  const links = [
    ["/", "Overview", can(me, "catalog.read")],
    ["/applications", "Applications", can(me, "catalog.read")],
    ["/pipelines", "Pipelines", can(me, "catalog.read")],
    ["/deployments", "Deployments", can(me, "catalog.read")],
    ["/environments", "Environments", can(me, "catalog.read")],
    ["/monitoring", "Monitoring", can(me, "catalog.read")],
    ["/objectives", "Objectives", can(me, "catalog.read")],
    ["/incidents", "Incidents", can(me, "catalog.read")],
    ["/security", "Security", can(me, "catalog.read")],
    ["/infrastructure", "Infrastructure", can(me, "catalog.read")],
    ["/costs", "Costs", can(me, "catalog.read")],
    ["/templates", "Templates", can(me, "catalog.read")],
    ["/teams", "Teams", can(me, "catalog.read")],
    ["/audit", "Audit log", can(me, "audit.read")],
    ["/settings", "Settings", true],
  ] as const;
  return (
    <div className="mx-auto max-w-6xl px-4 pb-16 sm:px-6">
      <a href="#main" className="bg-surface sr-only p-3 focus:not-sr-only focus:absolute">Skip to content</a>
      <header className="border-line mb-8 flex flex-wrap items-center gap-x-6 gap-y-2 border-b py-3">
        <span className="font-semibold">Developer Platform</span>
        <nav aria-label="Main" className="flex flex-wrap gap-x-1">
          {links.filter(([, , show]) => show).map(([to, label]) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                `rounded px-3 py-2 ${isActive ? "text-accent font-semibold underline underline-offset-8" : "text-muted hover:text-ink"}`
              }
            >
              {label}
            </NavLink>
          ))}
        </nav>
        <div className="ml-auto flex items-center gap-4">
          <span className="text-muted text-sm">{me.name}</span>
          <button className="button" disabled={leave.isPending} onClick={() => leave.mutate()}>Sign out</button>
        </div>
      </header>
      <main id="main" tabIndex={-1} className="outline-none">
        <Problem error={leave.error} />
        <Routes>
          <Route path="/settings" element={<Settings me={me} />} />
          {can(me, "audit.read") && <Route path="/audit" element={<AuditLog />} />}
          {can(me, "catalog.read") ? (
            <>
              <Route path="/" element={<Dashboard />} />
              <Route path="/applications" element={<Catalog me={me} />} />
              <Route path="/applications/new" element={<RegisterApplication me={me} />} />
              <Route path="/applications/:id" element={<ApplicationDetails me={me} />} />
              <Route path="/applications/:id/create" element={<CreateService />} />
              <Route path="/creations/:id" element={<CreationProgress me={me} />} />
              <Route path="/pipelines" element={<Pipelines />} />
              <Route path="/pipelines/:id" element={<PipelineRun me={me} />} />
              <Route path="/deployments" element={<Deployments />} />
              <Route path="/deployments/:id" element={<DeploymentDetails />} />
              <Route path="/environments" element={<Environments />} />
              <Route path="/services/:id/environments/:environment" element={<ResourceExplorer />} />
              <Route path="/services/:id/environments/:environment/secrets" element={<SecretsPage />} />
              <Route path="/services/:id/environments/:environment/monitoring" element={<ServiceMonitoring />} />
              <Route path="/services/:id/environments/:environment/traces/:trace" element={<TracePage />} />
              <Route path="/monitoring" element={<Monitoring me={me} />} />
              <Route path="/objectives" element={<Objectives me={me} />} />
              <Route path="/objectives/new" element={<NewObjective />} />
              <Route path="/objectives/:id" element={<ObjectiveDetails />} />
              <Route path="/incidents" element={<Incidents me={me} />} />
              <Route path="/incidents/new" element={<NewIncident />} />
              <Route path="/incidents/:id" element={<IncidentDetails />} />
              <Route path="/security" element={<Security me={me} />} />
              <Route path="/security/exceptions/new" element={<NewException />} />
              <Route path="/costs" element={<Costs me={me} />} />
              <Route path="/infrastructure" element={<Infrastructure me={me} />} />
              <Route path="/infrastructure/new" element={<NewInfrastructure />} />
              <Route path="/infrastructure/requests/:id" element={<InfrastructureRequest />} />
              <Route path="/templates" element={<Templates me={me} />} />
              <Route path="/teams" element={<Teams me={me} />} />
              <Route path="/teams/:id" element={<TeamPage me={me} />} />
            </>
          ) : (
            <Route path="/" element={<NoRole />} />
          )}
          <Route path="*" element={<p>This page does not exist, or your role does not include it.</p>} />
        </Routes>
      </main>
    </div>
  );
}

function NoRole() {
  return (
    <>
      <h1 className="mb-3">You have no role yet</h1>
      <p className="max-w-prose">
        You are signed in, but nobody has given you access. Ask a platform administrator to assign
        you a role and add you to your team.
      </p>
    </>
  );
}
