import { useQueries, useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import { Empty, Loaded, Table, Title } from "../components/ui";
import { get } from "../lib/api";
import { Release } from "./Release";

export type Environment = { slug: string; name: string; description: string; requires_approval: boolean };
type State = "running" | "not_deployed" | "unknown";
type Phase = "healthy" | "progressing" | "degraded";
type Resources = {
  service: string;
  application_id: string;
  state: State;
  observed_at: string;
  namespace: string;
  workload: { kind: string; phase: Phase; message: string; desired: number; ready: number; image: string } | null;
  pods: { name: string; node: string | null; phase: string; ready: boolean; restarts: number; problem: string | null; started_at: string | null }[];
  autoscaler: { minimum: number; maximum: number; current: number; desired: number; cpu_percent: number | null; cpu_target: number | null } | null;
  quotas: { resource: string; used: string; limit: string }[];
  warnings: { at: string | null; reason: string; about: string; message: string; count: number }[];
  sync: { status: string; health: string; revision: string } | null;
};

const PHASE: Record<Phase, [string, string]> = {
  healthy: ["text-good", "Healthy"],
  progressing: ["text-warn", "Changing"],
  degraded: ["text-bad", "Not healthy"],
};
const QUOTA: Record<string, string> = {
  pods: "Pods",
  "requests.cpu": "Reserved CPU",
  "requests.memory": "Reserved memory",
  "limits.memory": "Memory limit",
};

function Health({ data }: { data: Resources }) {
  if (data.state === "unknown") return <span className="text-warn font-medium">Unknown</span>;
  if (!data.workload) return <span className="text-muted">Not deployed</span>;
  const [color, label] = PHASE[data.workload.phase];
  return <span className={`${color} font-medium`}>{label}</span>;
}

const useEnvironments = () => useQuery({ queryKey: ["environments"], queryFn: () => get<Environment[]>("/environments"), staleTime: 300_000 });
const resources = (service: string, environment: string) => ({
  queryKey: ["resources", service, environment],
  queryFn: () => get<Resources>(`/services/${service}/environments/${environment}/resources`),
  refetchInterval: 5_000, // a change in the cluster must show within 10 seconds
});

export function Environments() {
  const query = useEnvironments();
  return (
    <>
      <Title>Environments</Title>
      <p className="mb-6 max-w-prose">
        Every service gets its own space in each environment, with its own limits and no network access to other services.
        All environments share one cluster, so this is not the same as separate production hardware.
      </p>
      <Loaded query={query}>
        {(environments) => (
          <Table head={["Environment", "Purpose", "Releases"]}>
            {environments.map((environment) => (
              <tr key={environment.slug}>
                <td className="font-medium">{environment.name}</td>
                <td>{environment.description}</td>
                <td>{environment.requires_approval ? "Needs approval" : "No approval"}</td>
              </tr>
            ))}
          </Table>
        )}
      </Loaded>
      <p className="text-muted mt-6">To see what is running, open an <Link to="/applications" className="link">application</Link>.</p>
    </>
  );
}

/** One service across all environments, for the application page. */
export function ServiceEnvironments({ service }: { service: string }) {
  const environments = useEnvironments().data ?? [];
  const seen = useQueries({ queries: environments.map((environment) => resources(service, environment.slug)) });
  return (
    <ul className="space-y-1">
      {environments.map((environment, i) => (
        <li key={environment.slug}>
          <Link to={`/services/${service}/environments/${environment.slug}`} className="link">{environment.name}</Link>{" "}
          {seen[i]?.data ? <Health data={seen[i].data} /> : seen[i]?.error ? <span className="text-warn">Unknown</span> : <span className="text-muted">Loading…</span>}
        </li>
      ))}
    </ul>
  );
}

export function ResourceExplorer() {
  const { id = "", environment = "" } = useParams();
  const query = useQuery(resources(id, environment));
  return (
    <Loaded query={query}>
      {(data) => (
        <>
          <Title>{data.service} in {environment}</Title>
          <p className="mb-6">
            <Health data={data} /> · <Link to={`/applications/${data.application_id}`} className="link">Application</Link> ·{" "}
            <Link to={`/services/${id}/environments/${environment}/monitoring`} className="link">Metrics, traces and logs</Link> ·{" "}
            <Link to={`/services/${id}/environments/${environment}/secrets`} className="link">Secrets</Link> · namespace{" "}
            <span className="font-mono text-sm">{data.namespace}</span> · seen at {new Date(data.observed_at).toLocaleTimeString()}
          </p>
          <Release service={id} environment={environment} />
          <h2 className="mb-3">Running now</h2>
          {data.state === "unknown" ? (
            <p role="status" className="border-warn text-warn max-w-prose border-l-4 py-1 pl-3">
              The cluster could not be reached, so the state of this service is not known. The service itself may be working normally.
            </p>
          ) : !data.workload ? (
            <Empty>This service is not running in this environment.</Empty>
          ) : (
            <Details data={data} workload={data.workload} />
          )}
        </>
      )}
    </Loaded>
  );
}

function Details({ data, workload }: { data: Resources; workload: NonNullable<Resources["workload"]> }) {
  const { autoscaler, sync } = data;
  return (
    <div className="space-y-8">
      <section>
        {workload.message && <p className="mb-3">{workload.message}</p>}
        <dl className="[&_dt]:text-muted grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]">
          <dt>Pods ready</dt><dd>{workload.ready} of {workload.desired}</dd>
          <dt>Image</dt><dd className="font-mono text-sm break-all">{workload.image}</dd>
          <dt>Autoscaling</dt>
          <dd>
            {autoscaler
              ? `${autoscaler.minimum} to ${autoscaler.maximum} pods, ${autoscaler.desired} wanted now. CPU ${autoscaler.cpu_percent === null ? "not measured yet" : `${autoscaler.cpu_percent}%`} of a ${autoscaler.cpu_target}% target`
              : "Off"}
          </dd>
          <dt>Matches Git</dt>
          <dd>{!sync ? "Not managed from Git" : sync.status === "Synced" ? "Yes" : sync.status === "OutOfSync" ? <span className="text-warn">No, it differs from Git</span> : "Unknown"}</dd>
        </dl>
      </section>
      <section>
        <h2 className="mb-3">Pods</h2>
        {data.pods.length === 0 ? <Empty>No pods are running.</Empty> : (
          <Table head={["Pod", "Status", "Restarts", "Node", "Started"]}>
            {data.pods.map((pod) => (
              <tr key={pod.name}>
                <td className="font-mono text-sm">{pod.name}</td>
                <td>
                  <span className={pod.ready ? "text-good" : "text-warn"}>{pod.ready ? "Ready" : pod.phase === "Running" ? "Not ready" : pod.phase}</span>
                  {pod.problem && <div className="text-bad text-sm">{pod.problem}</div>}
                </td>
                <td>{pod.restarts}</td>
                <td>{pod.node ?? "None"}</td>
                <td className="whitespace-nowrap">{pod.started_at ? new Date(pod.started_at).toLocaleString() : "–"}</td>
              </tr>
            ))}
          </Table>
        )}
      </section>
      {data.quotas.length > 0 && (
        <section>
          <h2 className="mb-3">Limits for this environment</h2>
          <Table head={["Resource", "Used", "Limit"]}>
            {data.quotas.map((quota) => (
              <tr key={quota.resource}><td>{QUOTA[quota.resource] ?? quota.resource}</td><td>{quota.used}</td><td>{quota.limit}</td></tr>
            ))}
          </Table>
        </section>
      )}
      <section>
        <h2 className="mb-3">Recent warnings</h2>
        {data.warnings.length === 0 ? <Empty>The cluster has reported no recent warnings.</Empty> : (
          <Table head={["Time", "Reason", "About", "Message"]}>
            {data.warnings.map((event, i) => (
              <tr key={i}>
                <td className="whitespace-nowrap">{event.at ? new Date(event.at).toLocaleString() : "–"}</td>
                <td>{event.reason}{event.count > 1 && ` (${event.count} times)`}</td>
                <td className="font-mono text-xs">{event.about}</td>
                <td className="max-w-md break-words">{event.message}</td>
              </tr>
            ))}
          </Table>
        )}
      </section>
    </div>
  );
}
