import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { Empty, Loaded, Problem, Table, Title } from "../components/ui";
import { get, type Me } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";

type Run = {
  id: string;
  service_id: string;
  service: string;
  application_id: string;
  attempt: number;
  event: string;
  branch: string;
  commit_sha: string;
  title: string;
  url: string;
  status: string;
  conclusion: string | null;
  started_at: string;
  finished_at: string | null;
  artifact_status: ArtifactStatus | null;
};
type Job = {
  id: number;
  name: string;
  status: string;
  conclusion: string | null;
  started_at: string | null;
  finished_at: string | null;
  failed_step: string | null;
};
type ArtifactStatus = "pending" | "verified" | "rejected";
type Artifact = {
  status: ArtifactStatus;
  reason: string | null;
  image: string | null;
  digest: string | null;
  signer: string | null;
  components: number | null;
  vulnerabilities: Record<string, number> | null;
  scanned_at: string | null;
  verified_at: string | null;
};
type Detail = Run & { jobs: Job[]; artifact: Artifact | null };

const RESULT: Record<string, [string, string]> = {
  success: ["text-good", "Passed"],
  failure: ["text-bad", "Failed"],
  timed_out: ["text-bad", "Timed out"],
  cancelled: ["text-muted", "Cancelled"],
  skipped: ["text-muted", "Skipped"],
};
const IMAGE: Record<ArtifactStatus, [string, string]> = {
  verified: ["text-good", "Verified"],
  pending: ["text-warn", "Waiting for verification"],
  rejected: ["text-bad", "Rejected"],
};

function Result({ status, conclusion }: { status: string; conclusion: string | null }) {
  const [color, label] =
    status !== "completed"
      ? ["text-warn", status === "in_progress" ? "Running" : "Waiting to start"]
      : (RESULT[conclusion ?? ""] ?? ["text-muted", (conclusion ?? "Unknown").replaceAll("_", " ")]);
  return <span className={`${color} font-medium`}>{label}</span>;
}

function duration(from: string | null, to: string | null) {
  if (!from || !to) return "–";
  const seconds = Math.max(0, Math.round((Date.parse(to) - Date.parse(from)) / 1000));
  return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

export function Pipelines() {
  const [params, setParams] = useSearchParams();
  const failed = params.get("show") === "failed";
  const service = params.get("service");
  const query = useInfiniteQuery({
    queryKey: ["pipelines", failed, service],
    queryFn: ({ pageParam }) => {
      const search = new URLSearchParams({ failed: String(failed) });
      if (service) search.set("service_id", service);
      if (pageParam) search.set("cursor", pageParam);
      return get<{ items: Run[]; next_cursor: string | null }>(`/pipelines?${search}`);
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: 15_000,
  });
  const show = (value: string) =>
    setParams((old) => {
      const next = new URLSearchParams(old);
      if (value) next.set("show", value);
      else next.delete("show");
      return next;
    });
  return (
    <>
      <Title>Pipelines</Title>
      <div className="mb-4 flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={failed} onChange={(e) => show(e.target.checked ? "failed" : "")} />
          Only failed
        </label>
        {service && <Link to="/pipelines" className="link">Show all services</Link>}
      </div>
      <Loaded query={query}>
        {({ pages }) => {
          const runs = pages.flatMap((page) => page.items);
          if (!runs.length) return <Empty>{failed ? "No pipeline has failed." : "No pipeline has run yet. The first one starts when a service is created."}</Empty>;
          return (
            <>
              <Table head={["Change", "Service", "Branch", "Result", "Image", "Started", "Took"]}>
                {runs.map((run) => (
                  <tr key={run.id}>
                    <td className="max-w-xs">
                      <Link to={`/pipelines/${run.id}`} className="link">{run.title || run.commit_sha.slice(0, 7)}</Link>
                      <div className="text-muted font-mono text-xs">{run.commit_sha.slice(0, 7)}{run.attempt > 1 && ` · attempt ${run.attempt}`}</div>
                    </td>
                    <td><Link to={`/applications/${run.application_id}`} className="link">{run.service}</Link></td>
                    <td className="max-w-40 break-words">{run.branch}</td>
                    <td><Result {...run} /></td>
                    <td>{run.artifact_status ? <span className={IMAGE[run.artifact_status][0]}>{IMAGE[run.artifact_status][1]}</span> : <span className="text-muted">None</span>}</td>
                    <td className="whitespace-nowrap">{new Date(run.started_at).toLocaleString()}</td>
                    <td className="whitespace-nowrap">{duration(run.started_at, run.finished_at)}</td>
                  </tr>
                ))}
              </Table>
              {query.hasNextPage && (
                <button className="button mt-4" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Show older runs</button>
              )}
            </>
          );
        }}
      </Loaded>
    </>
  );
}

export function PipelineRun({ me }: { me: Me }) {
  const { id } = useParams();
  const navigate = useNavigate();
  const query = useQuery({
    queryKey: ["pipeline", id],
    queryFn: () => get<Detail>(`/pipelines/${id}`),
    refetchInterval: (q) =>
      q.state.data?.status === "completed" && q.state.data.artifact?.status !== "pending" ? false : 5_000,
  });
  const again = useSubmit<Run>([["pipelines"]], (run) => void navigate(`/pipelines?service=${run.service_id}`));
  const [chosen, choose] = useState<number | null>(null);
  return (
    <Loaded query={query}>
      {(run) => {
        // Start with what people come here for: the job that failed.
        const open = chosen ?? run.jobs.find((job) => job.conclusion === "failure")?.id ?? null;
        return (
          <>
            <Title
              action={run.status === "completed" && can(me, "catalog.write") && (
                <button className="button" disabled={again.isPending} onClick={() => again.mutate({ path: `/pipelines/${run.id}/rerun`, method: "POST" })}>
                  {run.conclusion === "success" ? "Run again" : "Run failed jobs again"}
                </button>
              )}
            >
              {run.title || run.commit_sha.slice(0, 7)}
            </Title>
            <Problem error={again.error} />
            <p className="mb-6">
              <Result {...run} /> · <Link to={`/applications/${run.application_id}`} className="link">{run.service}</Link> · {run.branch} ·{" "}
              <span className="font-mono text-sm">{run.commit_sha.slice(0, 7)}</span> · attempt {run.attempt} ·{" "}
              <a href={run.url} className="link">View on GitHub</a>
            </p>
            {run.artifact && <ArtifactDetails artifact={run.artifact} />}
            <h2 className="mt-8 mb-3">Jobs</h2>
            <Table head={["Job", "Result", "Took", "Log"]}>
              {run.jobs.map((job) => (
                <tr key={job.id}>
                  <td>{job.name}{job.failed_step && <div className="text-bad text-sm">Failed at: {job.failed_step}</div>}</td>
                  <td><Result {...job} /></td>
                  <td className="whitespace-nowrap">{duration(job.started_at, job.finished_at)}</td>
                  <td>
                    {job.status === "completed" && job.conclusion !== "skipped" && (
                      <button className="link" aria-label={`Show the log of ${job.name}`} aria-pressed={open === job.id} onClick={() => choose(job.id)}>
                        {open === job.id ? "Shown below" : "Show"}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </Table>
            {open !== null && <JobLog key={open} run={run.id} job={open} name={run.jobs.find((job) => job.id === open)?.name ?? ""} />}
          </>
        );
      }}
    </Loaded>
  );
}

function ArtifactDetails({ artifact }: { artifact: Artifact }) {
  const [color, label] = IMAGE[artifact.status];
  const found = Object.entries(artifact.vulnerabilities ?? {}).filter(([, count]) => count > 0);
  return (
    <section aria-labelledby="image">
      <h2 id="image" className="mb-3">Image</h2>
      <p className={`${color} font-medium`}>{label}</p>
      {artifact.reason && <p>{artifact.reason}</p>}
      {artifact.status !== "verified" && <p className="text-muted">This image cannot be deployed.</p>}
      {artifact.status === "verified" && (
        <dl className="mt-3 grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr] [&_dt]:text-muted">
          <dt>Digest</dt><dd className="font-mono text-sm break-all">{artifact.digest}</dd>
          <dt>Signed by</dt><dd className="font-mono text-sm break-all">{artifact.signer}</dd>
          <dt>Components</dt><dd>{artifact.components}</dd>
          <dt>Vulnerabilities</dt>
          <dd>{found.length ? found.map(([level, count]) => `${count} ${level}`).join(", ") : "None known"}, scanned {new Date(artifact.scanned_at!).toLocaleString()}</dd>
        </dl>
      )}
    </section>
  );
}

/** Failures are at the end of a log. */
const startAtEnd = (element: HTMLElement | null) => {
  if (element) element.scrollTop = element.scrollHeight;
};

function JobLog({ run, job, name }: { run: string; job: number; name: string }) {
  const query = useQuery({
    queryKey: ["pipeline-log", run, job],
    queryFn: () => get<{ text: string; truncated: boolean }>(`/pipelines/${run}/logs?job=${job}`),
    staleTime: Infinity,
    retry: false,
  });
  return (
    <section aria-label={`Log of ${name}`} className="mt-8">
      <h2 className="mb-3">Log of {name}</h2>
      <Loaded query={query}>
        {(log) => (
          <>
            {log.truncated && <p className="text-muted mb-2">Only the end of this log is shown. The full log is on GitHub.</p>}
            <pre ref={startAtEnd} tabIndex={0} className="border-line bg-surface max-h-[32rem] overflow-auto border p-3 text-xs">{log.text}</pre>
          </>
        )}
      </Loaded>
    </section>
  );
}
