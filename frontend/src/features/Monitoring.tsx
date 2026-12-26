import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { Chart, clock } from "../components/Chart";
import { Empty, Loaded, Problem, Table, Title } from "../components/ui";
import { ApiError, get, type Me } from "../lib/api";
import { can } from "../lib/session";
import type { Environment } from "./Environments";

type Health = { service_id: string; service: string; application: string; rate: number | null; errors: number | null; p95: number | null };
type Numbers = {
  service: string;
  application_id: string;
  step: number;
  window: number;
  times: number[];
  rate: (number | null)[];
  errors: (number | null)[];
  p95: (number | null)[];
  memory: (number | null)[];
  releases: { id: string; at: string; version: string; state: string }[];
};
type Line = { id: string; at: string; level: string; message: string; exception: string | null; trace_id: string | null; version: string | null; pod: string | null };
type TraceSummary = { trace_id: string; at: string; name: string; seconds: number; failed: boolean };
type Span = {
  id: string; parent: string | null; name: string; service: string | null; offset: number; seconds: number;
  failed: boolean; message: string; attributes: Record<string, string>; hidden: boolean;
};
type TraceDetails = { trace_id: string; at: string; spans: Span[]; logs: Line[] | null };

const perSecond = (value: number) => `${value >= 10 ? value.toFixed(0) : Number(value.toPrecision(2))}/s`;
const percent = (value: number) => `${value === 0 || value >= 0.1 ? (value * 100).toFixed(0) : Number((value * 100).toPrecision(2))}%`;
const duration = (seconds: number) => (seconds >= 1 ? `${Number(seconds.toPrecision(3))} s` : `${Number((seconds * 1000).toPrecision(3))} ms`);
const RANGES = [[15, "15 minutes"], [60, "1 hour"], [360, "6 hours"], [1440, "24 hours"], [10080, "7 days"]] as const;

function Answering({ errors, rate }: { errors: number | null; rate: number | null }) {
  // No numbers is not good news, so it never gets the color of good news.
  if (!rate || errors === null) return <span className="text-warn font-medium">{rate === 0 ? "No requests" : "No data"}</span>;
  if (errors >= 0.05) return <span className="text-bad font-medium">Failing</span>;
  if (errors > 0) return <span className="text-warn font-medium">Some errors</span>;
  return <span className="text-good font-medium">No errors</span>;
}

export function Monitoring({ me }: { me: Me }) {
  const [search, setSearch] = useSearchParams();
  const environment = search.get("environment") ?? "production";
  const environments = useQuery({ queryKey: ["environments"], queryFn: () => get<Environment[]>("/environments"), staleTime: 300_000 });
  const query = useQuery({
    queryKey: ["monitoring", environment], queryFn: () => get<Health[]>(`/monitoring?environment=${encodeURIComponent(environment)}`), refetchInterval: 10_000,
  });
  const missing = useQuery({ queryKey: ["missing"], queryFn: () => get<string[]>("/monitoring/missing"), refetchInterval: 60_000 });
  const care = useQuery({ queryKey: ["platform-alerts"], queryFn: () => get<string[]>("/monitoring/alerts"), refetchInterval: 60_000 });
  return (
    <>
      <Title action={
        <label className="flex items-center gap-2">
          Environment
          <select className="field w-auto" value={environment} onChange={(event) => setSearch({ environment: event.target.value }, { replace: true })}>
            {(environments.data ?? [{ slug: environment, name: environment }]).map((item) => <option key={item.slug} value={item.slug}>{item.name}</option>)}
          </select>
        </label>
      }>Monitoring</Title>
      {!!missing.data?.length && (
        <p role="status" className="border-warn text-warn mb-4 border-l-4 py-1 pl-3">
          Not measured for at least 5 minutes: {missing.data.join(", ")}. Nobody would notice trouble there. Tell the platform team.
        </p>
      )}
      {!!care.data?.length && (
        <div role="status" className="border-warn text-warn mb-4 border-l-4 py-1 pl-3">
          <p>The platform itself needs care:</p>
          <ul className="list-disc pl-5">{care.data.map((text) => <li key={text}>{text}</li>)}</ul>
        </div>
      )}
      <Loaded query={query}>
        {(services) => services.length === 0 ? (
          <Empty>None of your services has been set up in this environment yet.</Empty>
        ) : (
          <Table head={["Service", "Last 2 minutes", "Traffic", "Failed", "95% faster than"]}>
            {services.map((item) => (
              <tr key={item.service_id}>
                <td>
                  <Link to={`/services/${item.service_id}/environments/${environment}/monitoring`} className="link">{item.service}</Link>
                  <div className="text-muted text-sm">{item.application}</div>
                </td>
                <td><Answering {...item} /></td>
                <td className="tabular-nums">{item.rate === null ? "–" : perSecond(item.rate)}</td>
                <td className="tabular-nums">{item.errors === null ? "–" : percent(item.errors)}</td>
                <td className="tabular-nums">{item.p95 === null ? "–" : duration(item.p95)}</td>
              </tr>
            ))}
          </Table>
        )}
      </Loaded>
      {can(me, "jobs.manage") && (
        <p className="text-muted mt-6">
          Dashboards for the cluster and the platform itself are in {location.hostname === "localhost" ? <a className="link" href="http://grafana.idp.localhost:28080/dashboards">Grafana</a> : "Grafana, for those with access to the cluster"}.
        </p>
      )}
    </>
  );
}

export function ServiceMonitoring() {
  const { id = "", environment = "" } = useParams();
  const [search, setSearch] = useSearchParams();
  const base = `/services/${id}/environments/${environment}`;
  const minutes = RANGES.find(([value]) => String(value) === search.get("minutes"))?.[0] ?? 60;
  const [from, to] = [Number(search.get("from")), Number(search.get("to"))];
  const period: [number, number] | null = from > 0 && to > from ? [from, to] : null;
  const failed = search.get("failed") === "yes";
  const query = useQuery({
    queryKey: ["metrics", id, environment, minutes], queryFn: () => get<Numbers>(`${base}/metrics?minutes=${minutes}`),
    refetchInterval: 10_000, placeholderData: keepPreviousData,
  });

  function change(values: Record<string, string | null>) {
    setSearch((old) => {
      for (const [name, value] of Object.entries(values)) {
        if (value === null) old.delete(name);
        else old.set(name, value);
      }
      return old;
    }, { replace: true });
  }
  /** The part of the address that limits traces and log lines to one moment or to the chosen range. */
  function limits() {
    const [start, end] = period ?? [Date.now() / 1000 - minutes * 60 + 60, null];
    const text = new URLSearchParams({ start: new Date(start * 1000).toISOString() });
    if (end) text.set("end", new Date(end * 1000).toISOString());
    return text;
  }
  const key = [id, environment, minutes, period?.join()];

  return (
    <>
      <Loaded query={query}>
        {(data) => {
          const pick = (i: number) => change({
            from: String(data.times[i]! - data.window), to: String(data.times[i]! + data.step), failed: (data.errors[i] ?? 0) > 0 ? "yes" : null,
          });
          const shared = { times: data.times, marks: data.releases.map((release) => ({ at: Date.parse(release.at) / 1000, label: `Deployment of ${release.version.slice(0, 7)}` })), period, onPick: pick };
          return (
            <>
              <Title action={
                <label className="flex items-center gap-2">
                  Show the last
                  <select className="field w-auto" value={minutes} onChange={(event) => change({ minutes: event.target.value, from: null, to: null })}>
                    {RANGES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                </label>
              }>{data.service} in {environment}</Title>
              <p className="mb-6">
                <Link to={base} className="link">Release and resources</Link> · <Link to={`/applications/${data.application_id}`} className="link">Application</Link>
              </p>
              <p className="text-muted mb-4">Select a moment in a chart to see its traces and log lines.{data.releases.length > 0 && " Dashed lines are deployments."}</p>
              <div className={`grid gap-x-8 gap-y-6 md:grid-cols-2 ${query.isPlaceholderData ? "opacity-50" : ""}`}>
                <Chart title="Failed requests" values={data.errors} format={percent} least={0.01} bad {...shared} />
                <Chart title="Traffic" values={data.rate} format={perSecond} least={0.1} {...shared} />
                <Chart title="95% of requests are faster than" values={data.p95} format={duration} least={0.01} {...shared} />
                <Chart title="Memory used, share of the limit" values={data.memory} format={percent} least={1} {...shared} />
              </div>
              <details className="mt-4">
                <summary className="link w-fit cursor-pointer">Show the numbers as a table</summary>
                <div className="mt-3 max-h-96 overflow-y-auto">
                  <Table head={["Time", "Failed", "Traffic", "95% faster than", "Memory"]}>
                    {data.times.map((time, i) => [time, i] as const).reverse().map(([time, i]) => (
                      <tr key={time} className="tabular-nums">
                        <td>{clock(time, minutes > 1440)}</td>
                        <td>{data.errors[i] == null ? "–" : percent(data.errors[i]!)}</td>
                        <td>{data.rate[i] == null ? "–" : perSecond(data.rate[i]!)}</td>
                        <td>{data.p95[i] == null ? "–" : duration(data.p95[i]!)}</td>
                        <td>{data.memory[i] == null ? "–" : percent(data.memory[i]!)}</td>
                      </tr>
                    ))}
                  </Table>
                </div>
              </details>
              {data.releases.length > 0 && (
                <p className="mt-4">
                  Deployments in this period:{" "}
                  {data.releases.map((release, i) => (
                    <span key={release.id}>{i > 0 && ", "}<Link to={`/deployments/${release.id}`} className="link">{release.version.slice(0, 7)} at {clock(Date.parse(release.at) / 1000, minutes > 1440)}</Link></span>
                  ))}
                </p>
              )}
            </>
          );
        }}
      </Loaded>
      {period && (
        <p role="status" className="border-accent mt-8 flex flex-wrap items-center gap-4 border-l-4 py-1 pl-3">
          <span>Showing {new Date(period[0] * 1000).toLocaleString()} to {new Date(period[1] * 1000).toLocaleTimeString()}</span>
          <button className="button" onClick={() => change({ from: null, to: null, failed: null })}>Show the latest</button>
        </p>
      )}
      <Traces base={base} queryKey={key} limits={limits} live={!period} failed={failed} onFailed={(on) => change({ failed: on ? "yes" : null })} />
      <Logs base={base} queryKey={key} limits={limits} fixed={!!period} />
    </>
  );
}

type Part = { base: string; queryKey: unknown[]; limits: () => URLSearchParams };

function Traces({ base, queryKey, limits, live, failed, onFailed }: Part & { live: boolean; failed: boolean; onFailed: (on: boolean) => void }) {
  const query = useQuery({
    queryKey: ["traces", ...queryKey, failed], refetchInterval: live ? 10_000 : false,
    queryFn: () => get<TraceSummary[]>(`${base}/traces?${limits()}&failed=${failed}`),
  });
  return (
    <section aria-labelledby="traces" className="mt-10">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <h2 id="traces">Traces</h2>
        <label className="flex items-center gap-2"><input type="checkbox" checked={failed} onChange={(event) => onFailed(event.target.checked)} /> Only failed</label>
      </div>
      <Loaded query={query}>
        {(traces) => traces.length === 0 ? <Empty>{failed ? "No failed request was traced in this period." : "No request was traced in this period."}</Empty> : (
          <div className="max-h-96 overflow-y-auto">
            <Table head={["Time", "Request", "Took", "Result"]}>
              {traces.map((trace) => (
                <tr key={trace.trace_id}>
                  <td className="whitespace-nowrap tabular-nums">{new Date(trace.at).toLocaleString()}</td>
                  <td><Link to={`${base}/traces/${trace.trace_id}`} className="link">{trace.name}</Link></td>
                  <td className="tabular-nums">{duration(trace.seconds)}</td>
                  <td>{trace.failed ? <span className="text-bad font-medium">Failed</span> : "Fine"}</td>
                </tr>
              ))}
            </Table>
          </div>
        )}
      </Loaded>
      <p className="text-muted mt-2 text-sm">Every failed or slow request is kept for 3 days, and one in five of the others.</p>
    </section>
  );
}

function Logs({ base, queryKey, limits, fixed }: Part & { fixed: boolean }) {
  const [live, setLive] = useState(true);
  const [level, setLevel] = useState("");
  const [typed, setTyped] = useState("");
  const [text, setText] = useState("");
  const query = useQuery({
    queryKey: ["logs", ...queryKey, level, text], refetchInterval: live && !fixed ? 2_000 : false,
    queryFn: () => get<Line[]>(`${base}/logs?${limits()}&${new URLSearchParams({ level, search: text })}`),
  });
  return (
    <section aria-labelledby="logs" className="mt-10">
      <h2 id="logs" className="mb-3">Log lines</h2>
      <form className="mb-4 flex flex-wrap items-center gap-3" onSubmit={(event) => { event.preventDefault(); setText(typed.trim()); }}>
        <input className="field w-64" type="search" aria-label="Text to find in log lines" placeholder="Find text" maxLength={200} value={typed} onChange={(event) => setTyped(event.target.value)} />
        <button className="button">Find</button>
        <select className="field w-auto" aria-label="Level" value={level} onChange={(event) => setLevel(event.target.value)}>
          <option value="">All levels</option><option value="warning">Warnings and errors</option><option value="error">Errors</option>
        </select>
        {!fixed && <label className="flex items-center gap-2"><input type="checkbox" checked={live} onChange={(event) => setLive(event.target.checked)} /> Keep updating</label>}
      </form>
      <Loaded query={query}>
        {(lines) => lines.length === 0 ? <Empty>No log line matches in this period.</Empty> : (
          <>
            <Lines lines={lines} base={base} />
            {lines.length >= 200 && <p className="text-muted mt-2 text-sm">These are the newest 200 lines. Select a moment in a chart, or find text, to see others.</p>}
          </>
        )}
      </Loaded>
    </section>
  );
}

function Lines({ lines, base }: { lines: Line[]; base?: string }) {
  return (
    <ol className="border-line divide-line max-h-[32rem] divide-y overflow-auto border-y font-mono text-sm" tabIndex={0} aria-label="Log lines">
      {lines.map((line) => (
        <li key={line.id} className="py-1.5">
          <span className="text-muted" title={[line.pod, line.version && `version ${line.version}`].filter(Boolean).join(", ")}>{new Date(line.at).toLocaleTimeString()}</span>{" "}
          {line.level && <span className={/error|critical|fatal/.test(line.level) ? "text-bad" : line.level.startsWith("warn") ? "text-warn" : "text-muted"}>{line.level}</span>}{" "}
          <span className="break-all whitespace-pre-wrap">{line.message}</span>{" "}
          {base && line.trace_id && <Link to={`${base}/traces/${line.trace_id}`} className="link">trace</Link>}
          {line.exception && <pre className="text-bad mt-1 overflow-x-auto pl-4 text-xs">{line.exception}</pre>}
        </li>
      ))}
    </ol>
  );
}

/** Children directly below their parent, each with its depth. */
export function arrange<T extends { id: string; parent: string | null }>(spans: T[]) {
  const known = new Set(spans.map((span) => span.id));
  const children = Map.groupBy(spans, (span) => (span.parent && known.has(span.parent) && span.parent !== span.id ? span.parent : ""));
  const result: { span: T; depth: number }[] = [];
  const add = (parent: string, depth: number) => {
    const next = children.get(parent) ?? [];
    children.delete(parent); // a damaged trace can contain a loop
    for (const span of next) { result.push({ span, depth }); add(span.id, depth + 1); }
  };
  add("", 0);
  return result;
}

export function TracePage() {
  const { id = "", environment = "", trace = "" } = useParams();
  const base = `/services/${id}/environments/${environment}`;
  const query = useQuery({ queryKey: ["trace", id, environment, trace], queryFn: () => get<TraceDetails>(`${base}/traces/${trace}`), retry: false });
  const missing = query.error instanceof ApiError && query.error.code === "trace_not_found";
  return (
    <>
      <Title>Trace</Title>
      <p className="mb-6"><Link to={`${base}/monitoring`} className="link">Monitoring</Link> · <span className="font-mono text-sm break-all">{trace}</span></p>
      {missing ? (
        <div className="space-y-4">
          <Empty>
            This trace was not found. The platform keeps every failed or slow request for 3 days, and one in five of the others.
            A request from the last few seconds may still be on its way.
          </Empty>
          <button className="button" onClick={() => void query.refetch()}>Look again</button>
        </div>
      ) : <Loaded query={query}>{(data) => <Waterfall data={data} />}</Loaded>}
    </>
  );
}

function Waterfall({ data }: { data: TraceDetails }) {
  const total = Math.max(...data.spans.map((span) => span.offset + span.seconds), 1e-6);
  return (
    <>
      <p className="mb-4">Started {new Date(data.at).toLocaleString()} and took {duration(total)}.</p>
      <ol className="border-line divide-line divide-y border-y" aria-label="Steps">
        {arrange(data.spans).map(({ span, depth }) => (
          <li key={span.id} className="py-2">
            <div className="grid items-center gap-x-4 gap-y-1 sm:grid-cols-[minmax(0,2fr)_minmax(0,3fr)_5rem]">
              <div className="min-w-0 break-words" style={{ paddingLeft: `${Math.min(depth, 8) * 0.75}rem` }}>
                <span className={span.hidden ? "text-muted" : "font-medium"}>{span.name}</span>{" "}
                {span.failed && <span className="text-bad font-medium">Failed</span>}
                {span.service && <div className="text-muted text-sm">{span.service}</div>}
              </div>
              <div className="relative h-3" aria-hidden>
                <div className={`absolute h-full min-w-0.5 rounded-sm ${span.hidden ? "bg-control" : span.failed ? "bg-bad" : "bg-accent"}`} style={{ left: `${(span.offset / total) * 100}%`, width: `${(span.seconds / total) * 100}%` }} />
              </div>
              <div className="text-sm tabular-nums sm:text-right">{duration(span.seconds)}</div>
            </div>
            {span.message && <p className="text-bad mt-1 break-words">{span.message}</p>}
            {Object.keys(span.attributes).length > 0 && (
              <details className="mt-1 text-sm">
                <summary className="link w-fit cursor-pointer">Details</summary>
                <dl className="[&_dt]:text-muted mt-2 grid gap-x-6 gap-y-1 sm:grid-cols-[max-content_1fr]">
                  {Object.entries(span.attributes).map(([name, value]) => [<dt key={name}>{name}</dt>, <dd key={`${name}=`} className="font-mono break-all">{value}</dd>])}
                </dl>
              </details>
            )}
          </li>
        ))}
      </ol>
      {data.spans.some((span) => span.hidden) && <p className="text-muted mt-2 text-sm">Hidden services belong to teams you are not in.</p>}
      <section aria-labelledby="trace-logs" className="mt-8">
        <h2 id="trace-logs" className="mb-3">Log lines of this trace</h2>
        {data.logs === null ? <Problem error={new ApiError(503, "logs", "The log lines could not be read. The trace itself is complete.")} />
          : data.logs.length === 0 ? <Empty>The services wrote nothing while they handled this.</Empty> : <Lines lines={data.logs} />}
      </section>
    </>
  );
}
