import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { ServicePicker } from "../components/ServicePicker";
import { Empty, Field, Loaded, Problem, Table, Title } from "../components/ui";
import { get, type Me, type Page } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";

export type Incident = {
  id: string; number: number; title: string; severity: number; state: State; source: string; service_id: string; service: string;
  environment: string; firing: string[]; deployment_id: string | null; lead: string | null; started_at: string; detected_at: string;
  recovered_at: string | null; resolved_at: string | null;
};
type State = "detected" | "acknowledged" | "investigating" | "mitigating" | "resolved" | "closed";
type Detail = Incident & {
  acknowledged_at: string | null; closed_at: string | null; has_report: boolean; can_edit: boolean; next_states: State[];
  events: { at: string; kind: string; message: string; actor: string; deployment_id: string | null }[];
};

const STATES: Record<State, [string, string]> = {
  detected: ["text-bad", "Nobody is on it yet"], acknowledged: ["text-warn", "Someone is on it"], investigating: ["text-warn", "Looking for the cause"],
  mitigating: ["text-warn", "Being repaired"], resolved: ["text-good", "Resolved"], closed: ["text-muted", "Closed"],
};
const MOVES: Record<State, string> = {
  detected: "", acknowledged: "Take it on", investigating: "Look for the cause", mitigating: "Start the repair", resolved: "Mark as resolved", closed: "Close",
};
const KINDS: Record<string, string> = { alert: "Alert", deployment: "Release", configuration: "Settings", state: "State", note: "Note" };
const SEVERITIES = { 1: "1, most serious", 2: "2", 3: "3", 4: "4, least serious" };

export function lasted(from: string, to: string | null) {
  const minutes = Math.max(0, Math.round(((to ? Date.parse(to) : Date.now()) - Date.parse(from)) / 60_000));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export function Incidents({ me }: { me: Me }) {
  const [search, setSearch] = useSearchParams();
  const state = search.get("show") === "all" ? "all" : "open";
  const query = useInfiniteQuery({
    queryKey: ["incidents", state], initialPageParam: "", refetchInterval: 10_000,
    queryFn: ({ pageParam }) => get<Page<Incident>>(`/incidents?state=${state}${pageParam && `&cursor=${pageParam}`}`),
    getNextPageParam: (page) => page.next_cursor,
  });
  return (
    <>
      <Title action={can(me, "reliability.manage") && <Link to="/incidents/new" className="button">Report an incident</Link>}>Incidents</Title>
      <label className="mb-4 flex items-center gap-2">
        <input type="checkbox" checked={state === "all"} onChange={(event) => setSearch(event.target.checked ? { show: "all" } : {}, { replace: true })} />
        Include closed ones
      </label>
      <Loaded query={query}>
        {(data) => {
          const items = data.pages.flatMap((page) => page.items);
          if (!items.length) return <Empty>{state === "all" ? "There has been no incident." : "No open incident is known."}</Empty>;
          return (
            <>
              <Table head={["Incident", "Severity", "State", "Service", "Started", "Lasted"]}>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td><Link to={`/incidents/${item.id}`} className="link">{item.number}. {item.title}</Link></td>
                    <td>{item.severity}</td>
                    <td className={`${STATES[item.state][0]} font-medium`}>{STATES[item.state][1]}</td>
                    <td>{item.service}<div className="text-muted text-sm">{item.environment}</div></td>
                    <td className="whitespace-nowrap">{new Date(item.started_at).toLocaleString()}</td>
                    <td className="whitespace-nowrap">{lasted(item.started_at, item.recovered_at)}{!item.recovered_at && " so far"}</td>
                  </tr>
                ))}
              </Table>
              {query.hasNextPage && <button className="button mt-4" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Show older</button>}
            </>
          );
        }}
      </Loaded>
    </>
  );
}

export function NewIncident() {
  const navigate = useNavigate();
  const submit = useSubmit<Incident>([["incidents"]], (made) => void navigate(`/incidents/${made.id}`));
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
    submit.mutate({
      path: "/incidents", method: "POST",
      body: {
        service_id: form.service, environment: form.environment, title: form.title, severity: Number(form.severity),
        started_at: form.started ? new Date(form.started).toISOString() : null,
      },
    });
  };
  return (
    <>
      <Title>Report an incident</Title>
      <form onSubmit={send} className="max-w-lg space-y-5">
        <Field label="What is wrong?">{(id) => <input id={id} name="title" className="field" required minLength={3} maxLength={200} />}</Field>
        <ServicePicker />
        <SeverityField value={3} />
        <Field label="Since when?" hint="Leave it empty if it just started.">{(id, hint) => <input id={id} aria-describedby={hint} name="started" type="datetime-local" className="field" />}</Field>
        <Problem error={submit.error} />
        <button className="button primary" disabled={submit.isPending}>Report</button>
      </form>
    </>
  );
}

function SeverityField({ value }: { value: number }) {
  return (
    <Field label="Severity">
      {(id) => <select id={id} name="severity" className="field" defaultValue={value}>{Object.entries(SEVERITIES).map(([number, label]) => <option key={number} value={number}>{label}</option>)}</select>}
    </Field>
  );
}

export function IncidentDetails() {
  const { id = "" } = useParams();
  const query = useQuery({ queryKey: ["incident", id], queryFn: () => get<Detail>(`/incidents/${id}`), refetchInterval: 5_000 });
  return (
    <Loaded query={query}>
      {(item) => {
        const start = Math.floor(Date.parse(item.started_at) / 1000) - 300;
        const end = Math.ceil((item.recovered_at ? Date.parse(item.recovered_at) : Date.now()) / 1000) + 60;
        const place = `/services/${item.service_id}/environments/${item.environment}`;
        return (
          <>
            <Title>{item.number}. {item.title}</Title>
            <p role="status" className="mb-2"><span className={`${STATES[item.state][0]} font-medium`}>{STATES[item.state][1]}</span></p>
            {item.firing.length > 0 && <p className="border-bad text-bad mb-4 border-l-4 py-1 pl-3">Alerts are still firing: {item.firing.join(", ")}</p>}
            <dl className="[&_dt]:text-muted mb-6 grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]">
              <dt>Severity</dt><dd>{item.severity}</dd>
              <dt>Service</dt><dd><Link to={place} className="link">{item.service} in {item.environment}</Link></dd>
              <dt>Started</dt><dd>{new Date(item.started_at).toLocaleString()}, noticed after {lasted(item.started_at, item.detected_at)}</dd>
              <dt>Works again</dt><dd>{item.recovered_at ? `Since ${new Date(item.recovered_at).toLocaleString()}, after ${lasted(item.started_at, item.recovered_at)}` : <span className="text-warn">Not yet</span>}</dd>
              <dt>Working on it</dt><dd>{item.lead ?? "Nobody"}</dd>
              <dt>Likely cause</dt><dd>{item.deployment_id ? <Link to={`/deployments/${item.deployment_id}`} className="link">The release shortly before it</Link> : "No release in the hour before"}</dd>
              <dt>Evidence</dt><dd><Link to={`${place}/monitoring?minutes=${minutesBack(start)}&from=${start}&to=${end}&failed=yes`} className="link">Traces and logs from this time</Link></dd>
            </dl>
            <Work key={item.state} item={item} />
            <section className="mt-8">
              <h2 className="mb-3">Timeline</h2>
              <Table head={["Time", "Kind", "What happened", "By"]}>
                {item.events.map((event, i) => (
                  <tr key={i}>
                    <td className="whitespace-nowrap">{new Date(event.at).toLocaleString()}</td>
                    <td>{KINDS[event.kind] ?? event.kind}</td>
                    <td className="break-words whitespace-pre-wrap">{event.deployment_id ? <Link to={`/deployments/${event.deployment_id}`} className="link">{event.message}</Link> : event.message}</td>
                    <td className="whitespace-nowrap">{event.actor === "system" ? "Platform" : event.actor}</td>
                  </tr>
                ))}
              </Table>
            </section>
            <Report item={item} />
          </>
        );
      }}
    </Loaded>
  );
}

/** The shortest range on the monitoring page that still shows the start. */
function minutesBack(start: number) {
  const minutes = (Date.now() / 1000 - start) / 60;
  return [15, 60, 360, 1440].find((range) => range > minutes) ?? 10080;
}

function Work({ item }: { item: Detail }) {
  const [judging, setJudging] = useState(false);
  const submit = useSubmit<Detail>([["incident", item.id], ["incidents"]], () => setJudging(false));
  const base = `/incidents/${item.id}`;
  if (!item.can_edit || item.state === "closed") return null;
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement;
    const message = String(new FormData(form).get("message"));
    if (button.value === "note") submit.mutate({ path: `${base}/notes`, method: "POST", body: { message } }, { onSuccess: () => form.reset() });
    else submit.mutate({ path: `${base}/transition`, method: "POST", body: { state: button.value, message } });
  };
  const judge = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    submit.mutate({ path: `${base}/severity`, method: "POST", body: { severity: Number(form.get("severity")), reason: form.get("reason") } });
  };
  return (
    <div className="space-y-4">
      {judging ? (
        <form onSubmit={judge} className="max-w-lg space-y-3">
          <SeverityField value={item.severity} />
          <Field label="Why?">{(id) => <input id={id} name="reason" className="field" required minLength={3} maxLength={500} />}</Field>
          <div className="flex gap-3">
            <button className="button primary" disabled={submit.isPending}>Change severity</button>
            <button type="button" className="button" onClick={() => setJudging(false)}>Cancel</button>
          </div>
        </form>
      ) : (
        <form onSubmit={send} className="max-w-lg space-y-3">
          <Field label="What did you find or do?">{(id) => <textarea id={id} name="message" className="field" rows={2} maxLength={2000} />}</Field>
          <div className="flex flex-wrap gap-3">
            {item.next_states.map((state, i) => (
              <button key={state} className={`button ${i === 0 ? "primary" : ""}`} value={state} disabled={submit.isPending}>
                {item.state === "resolved" && state === "investigating" ? "It is not over" : MOVES[state]}
              </button>
            ))}
            <button className="button" value="note" disabled={submit.isPending}>Only add a note</button>
            <button type="button" className="button" onClick={() => setJudging(true)}>Change severity</button>
          </div>
        </form>
      )}
      <Problem error={submit.error} />
    </div>
  );
}

function Report({ item }: { item: Detail }) {
  const [editing, setEditing] = useState(false);
  const query = useQuery({
    queryKey: ["incident", item.id, "report"], queryFn: () => get<{ text: string; saved: boolean }>(`/incidents/${item.id}/report`),
    enabled: editing || item.has_report, refetchOnWindowFocus: false, // never replaces what someone is typing
  });
  const submit = useSubmit([["incident", item.id]], () => setEditing(false));
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit.mutate({ path: `/incidents/${item.id}/report`, method: "PUT", body: { text: new FormData(event.currentTarget).get("text") } });
  };
  const over = item.state === "resolved" || item.state === "closed";
  if (!over && !item.has_report) return null;
  return (
    <section className="mt-8">
      <h2 className="mb-3">Report</h2>
      {!editing && !item.has_report && (
        <p className="mb-3 max-w-prose">
          {item.severity <= 2 ? "An incident this serious can be closed once its report is written." : "A report is optional at this severity."} The platform prepares one from the timeline.
        </p>
      )}
      {(editing || item.has_report) && (
        <Loaded query={query}>
          {(report) => editing ? (
            <form onSubmit={send} className="space-y-3">
              <Field label="Text" hint="Replace every TODO with what you learned.">
                {(id, hint) => <textarea id={id} aria-describedby={hint} name="text" className="field font-mono text-sm" rows={24} required maxLength={50_000} defaultValue={report.text} />}
              </Field>
              <div className="flex gap-3">
                <button className="button primary" disabled={submit.isPending}>Save report</button>
                <button type="button" className="button" onClick={() => setEditing(false)}>Cancel</button>
              </div>
              <Problem error={submit.error} />
            </form>
          ) : <pre className="border-line overflow-x-auto border-y py-4 font-sans whitespace-pre-wrap">{report.text}</pre>}
        </Loaded>
      )}
      {!editing && item.can_edit && item.state !== "closed" && <button className="button mt-3" onClick={() => setEditing(true)}>{item.has_report ? "Edit report" : "Write report"}</button>}
    </section>
  );
}
