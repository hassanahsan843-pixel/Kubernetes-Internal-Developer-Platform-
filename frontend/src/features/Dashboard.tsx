import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { Loaded, Title } from "../components/ui";
import { get, type Page } from "../lib/api";
import type { Summary } from "./Deployments";
import type { Incident } from "./Incidents";
import type { Objective } from "./Objectives";

type Health = { service: string; rate: number | null; errors: number | null };
type Run = { status: string };
type Answer = [text: string, color?: "text-good" | "text-warn" | "text-bad"];

/** One question and its answer. Without an answer it says so, in the color of a warning. */
function Fact<T>({ name, to, path, answer }: { name: ReactNode; to: string; path: string; answer: (data: T) => Answer }) {
  const query = useQuery({ queryKey: ["overview", path], queryFn: () => get<T>(path), refetchInterval: 15_000 });
  const [text, color = ""] = query.data === undefined ? [query.isError ? "Unknown" : "Loading…", query.isError ? "text-warn" as const : undefined] : answer(query.data);
  const minutes = Math.round((Date.now() - query.dataUpdatedAt) / 60_000);
  return (
    <li className="flex flex-wrap justify-between gap-x-6 py-2.5">
      <Link to={to} className="link">{name}</Link>
      <span className={`${color} text-right`}>
        {text}
        {query.data !== undefined && query.isError && <span className="text-warn"> (could not refresh, {minutes < 1 ? "under a minute" : `${minutes} min`} old)</span>}
      </span>
    </li>
  );
}

function health(items: Health[]): Answer {
  const failing = items.filter((item) => (item.errors ?? 0) >= 0.05).map((item) => item.service);
  const silent = items.filter((item) => !item.rate).length;
  const rest = silent ? `${silent} of ${items.length} without traffic` : "";
  if (failing.length) return [[`Failing: ${failing.join(", ")}`, rest].filter(Boolean).join("; "), "text-bad"];
  if (!items.length) return ["Nothing runs in production"];
  return rest ? [`${rest}, the others answer`, "text-warn"] : [`All ${items.length} answer`, "text-good"];
}

export function Dashboard() {
  const query = useQuery({
    queryKey: ["dashboard"],
    queryFn: () => get<{ applications: Record<string, number> }>("/dashboard"),
  });
  return (
    <>
      <Title>Overview</Title>
      <Loaded query={query}>
        {({ applications: counts }) => {
          const total = Object.values(counts).reduce((sum, n) => sum + n, 0);
          return (
            <p className="text-lg">
              <Link to="/applications" className="link">
                {total} registered {total === 1 ? "application" : "applications"}
              </Link>
              {total > 0 && `: ${counts.active ?? 0} active`}
              {counts.registering ? `, ${counts.registering} still registering` : ""}
              {counts.retired ? `, ${counts.retired} retired` : ""}
            </p>
          );
        }}
      </Loaded>
      <h2 className="mt-10 mb-2">Right now</h2>
      <ul className="divide-line border-line max-w-2xl divide-y border-y">
        <Fact<Page<Incident>> name="Incidents" to="/incidents" path="/incidents?state=open&limit=100" answer={({ items, next_cursor }) => {
          const open = items.filter((item) => item.state !== "resolved");
          if (!open.length) return [items.length ? "None open, some wait for their report" : "None open", "text-good"];
          return [`${open.length}${next_cursor ? " or more" : ""} open, the worst has severity ${Math.min(...open.map((item) => item.severity))}`, "text-bad"];
        }} />
        <Fact<Health[]> name="Services in production" to="/monitoring" path="/monitoring?environment=production" answer={health} />
        <Fact<Objective[]> name="Objectives" to="/objectives" path="/slos" answer={(items) => {
          const missed = items.filter((item) => item.policy === "blocked").length;
          const unknown = items.filter((item) => item.policy === "unknown").length;
          if (!items.length) return ["None set"];
          if (missed) return [`${missed} of ${items.length} missed`, "text-bad"];
          return unknown ? [`${unknown} of ${items.length} not measured, no other missed`, "text-warn"] : [`All ${items.length} reached`, "text-good"];
        }} />
        <Fact<Page<Summary>> name="Deployments in progress" to="/deployments" path="/deployments?active=true&limit=100" answer={({ items, next_cursor }) => [items.length ? `${items.length}${next_cursor ? " or more" : ""}` : "None"]} />
        <Fact<Page<Summary>> name="Latest deployments" to="/deployments" path="/deployments?limit=10" answer={({ items }) => {
          const bad = items.filter((item) => ["failed", "rolled_back", "rollback_failed"].includes(item.state)).length;
          if (!items.length) return ["None yet"];
          return bad ? [`${bad} of the last ${items.length} failed`, "text-warn"] : [`None of the last ${items.length} failed`, "text-good"];
        }} />
        <Fact<Page<Run>> name="Running pipelines" to="/pipelines" path="/pipelines?limit=25" answer={({ items }) => {
          const running = items.filter((item) => item.status !== "completed").length;
          return [running ? `${running}` : "None"];
        }} />
      </ul>
      <p className="text-muted mt-4 max-w-prose">Cluster capacity is not measured here yet.</p>
    </>
  );
}
