import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Empty, Field, Loaded, Problem, Table, Title } from "../components/ui";
import { get, type Me } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";
import { ServicePicker } from "../components/ServicePicker";

export type Objective = {
  id: string; service_id: string; service: string; environment: string; kind: "availability" | "latency"; objective: number;
  threshold_ms: number | null; window_days: number; good: number; total: number; compliance: number | null; remaining: number | null;
  policy: "open" | "careful" | "blocked" | "unknown"; measured_at: string | null; alerts_published: boolean; can_edit: boolean;
};
type Budget = Objective & { days: { day: string; bad: number; total: number; remaining: number | null }[] };

const POLICY = {
  open: ["text-good", "On target"],
  careful: ["text-warn", "Budget nearly used up"],
  blocked: ["text-bad", "Missed"],
  unknown: ["text-warn", "No requests measured"],
} as const;
const THRESHOLDS = [50, 100, 250, 500, 1000, 2500, 5000];
const HOUR = 3_600_000;
const count = (value: number) => Math.round(value).toLocaleString();
/** Rounds towards failure, so 99.996% never reads as 100%. */
export const share = (value: number) => `${(Math.floor(value * 100_000) / 1000).toLocaleString(undefined, { maximumFractionDigits: 3 })}%`;
export const left = (value: number | null) => (value === null ? "–" : value < 0 ? `Overspent by ${Math.ceil(-value * 100)}%` : `${Math.floor(value * 100)}%`);

export const promise = (item: Pick<Objective, "kind" | "objective" | "threshold_ms">) =>
  item.kind === "latency" ? `${item.objective}% answered within ${item.threshold_ms} ms` : `${item.objective}% without a server error`;

function State({ item }: { item: Objective }) {
  const [color, label] = POLICY[item.policy];
  const old = item.measured_at && Date.now() - Date.parse(item.measured_at) > HOUR;
  return (
    <>
      <span className={`${color} font-medium`}>{label}</span>
      {old && <div className="text-warn text-sm">Last measured {new Date(item.measured_at!).toLocaleString()}</div>}
    </>
  );
}

export function Objectives({ me }: { me: Me }) {
  const query = useQuery({ queryKey: ["slos"], queryFn: () => get<Objective[]>("/slos"), refetchInterval: 60_000 });
  return (
    <>
      <Title action={can(me, "reliability.manage") && <Link to="/objectives/new" className="button primary">Add an objective</Link>}>Objectives</Title>
      <p className="mb-6 max-w-prose">
        An objective says how many requests must go well. The rest is the error budget. While it lasts,
        releases go on. When less than a quarter is left, production needs the canary strategy. When it is used up,
        only a site reliability engineer can release a repair.
      </p>
      <Loaded query={query}>
        {(items) => items.length === 0 ? <Empty>Nobody has set an objective yet.</Empty> : (
          <Table head={["Service", "Objective", "State", "Reached", "Budget left"]}>
            {items.map((item) => (
              <tr key={item.id}>
                <td><Link to={`/objectives/${item.id}`} className="link">{item.service}</Link><div className="text-muted text-sm">{item.environment}</div></td>
                <td>{promise(item)}<div className="text-muted text-sm">over {item.window_days} days</div></td>
                <td><State item={item} /></td>
                <td className="tabular-nums">{item.compliance === null ? "–" : share(item.compliance)}</td>
                <td className="tabular-nums">{left(item.remaining)}</td>
              </tr>
            ))}
          </Table>
        )}
      </Loaded>
    </>
  );
}

export function NewObjective() {
  const navigate = useNavigate();
  const [kind, setKind] = useState("availability");
  const submit = useSubmit<Objective>([["slos"]], (made) => void navigate(`/objectives/${made.id}`));
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
    submit.mutate({
      path: "/slos", method: "POST",
      body: {
        service_id: form.service, environment: form.environment, kind, objective: Number(form.objective), window_days: Number(form.window),
        ...(kind === "latency" ? { threshold_ms: Number(form.threshold) } : {}),
      },
    });
  };
  return (
    <>
      <Title>Add an objective</Title>
      <form onSubmit={send} className="max-w-lg space-y-5">
        <ServicePicker />
        <Field label="What counts as good">
          {(id) => (
            <select id={id} className="field" value={kind} onChange={(event) => setKind(event.target.value)}>
              <option value="availability">No server error</option>
              <option value="latency">A fast answer</option>
            </select>
          )}
        </Field>
        {kind === "latency" && (
          <Field label="Fast means within">
            {(id) => <select id={id} name="threshold" className="field" defaultValue={250}>{THRESHOLDS.map((ms) => <option key={ms} value={ms}>{ms} ms</option>)}</select>}
          </Field>
        )}
        <Numbers objective={99.5} window={30} />
        <Problem error={submit.error} />
        <button className="button primary" disabled={submit.isPending}>Add objective</button>
      </form>
    </>
  );
}

function Numbers({ objective, window }: { objective: number; window: number }) {
  const [value, setValue] = useState(String(objective));
  const [days, setDays] = useState(window);
  const minutes = (1 - Number(value) / 100) * days * 1440;
  return (
    <>
      <Field label="Share of good requests in percent" hint={Number(value) >= 50 && Number(value) < 100 ? `As much as ${minutes >= 120 ? `${(minutes / 60).toFixed(1)} hours` : `${minutes.toFixed(1)} minutes`} of full outage in ${days} days. This is a target, not a contract.` : undefined}>
        {(id, hint) => <input id={id} aria-describedby={hint} name="objective" type="number" className="field" required min={50} max={99.99} step={0.01} value={value} onChange={(event) => setValue(event.target.value)} />}
      </Field>
      <Field label="Counted over">
        {(id) => <select id={id} name="window" className="field" value={days} onChange={(event) => setDays(Number(event.target.value))}><option value={7}>7 days</option><option value={30}>30 days</option></select>}
      </Field>
    </>
  );
}

export function ObjectiveDetails() {
  const { id = "" } = useParams();
  const query = useQuery({ queryKey: ["slo", id], queryFn: () => get<Budget>(`/slos/${id}/budget`), refetchInterval: 60_000 });
  return (
    <Loaded query={query}>
      {(item) => (
        <>
          <Title>{item.service} in {item.environment}</Title>
          <p className="mb-4 text-lg">{promise(item)}, over {item.window_days} days</p>
          <dl className="[&_dt]:text-muted grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]">
            <dt>State</dt><dd role="status"><State item={item} /></dd>
            <dt>Budget left</dt><dd className="tabular-nums">{left(item.remaining)}</dd>
            <dt>Reached</dt><dd className="tabular-nums">{item.compliance === null ? "–" : `${share(item.compliance)} of ${count(item.total)} requests`}</dd>
            <dt>Alerts</dt><dd>{item.alerts_published ? "Active" : <span className="text-warn">On their way to the cluster</span>}</dd>
            <dt>Service</dt><dd><Link to={`/services/${item.service_id}/environments/${item.environment}/monitoring`} className="link">Traffic, traces and logs</Link></dd>
          </dl>
          <section className="mt-8">
            <h2 className="mb-3">Day by day</h2>
            {item.days.length ? (
              <Table head={["Day (UTC)", "Requests", item.kind === "latency" ? "Too slow" : "Failed", "Budget left afterwards"]}>
                {item.days.toReversed().map((day) => (
                  <tr key={day.day} className="tabular-nums">
                    <td>{day.day.slice(0, 10)}</td>
                    <td>{count(day.total)}</td>
                    <td>{count(day.bad)}</td>
                    <td className={day.remaining !== null && day.remaining <= 0 ? "text-bad" : ""}>{left(day.remaining)}</td>
                  </tr>
                ))}
              </Table>
            ) : <Empty>No requests were measured. The first numbers appear within five minutes of the first request.</Empty>}
          </section>
          {item.can_edit && <Edit key={`${item.objective}-${item.window_days}`} item={item} />}
        </>
      )}
    </Loaded>
  );
}

function Edit({ item }: { item: Objective }) {
  const navigate = useNavigate();
  const [removing, setRemoving] = useState(false);
  const change = useSubmit<Objective>([["slo", item.id], ["slos"]]);
  const remove = useSubmit([["slos"]], () => void navigate("/objectives"));
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    change.mutate({ path: `/slos/${item.id}`, method: "PATCH", body: { objective: Number(form.get("objective")), window_days: Number(form.get("window")) } });
  };
  return (
    <section className="mt-10">
      <h2 className="mb-3">Change it</h2>
      <form onSubmit={send} className="max-w-lg space-y-5">
        <Numbers objective={item.objective} window={item.window_days} />
        <div className="flex flex-wrap gap-3">
          <button className="button primary" disabled={change.isPending}>Save</button>
          {removing ? (
            <>
              <button type="button" className="button" disabled={remove.isPending} onClick={() => remove.mutate({ path: `/slos/${item.id}`, method: "DELETE" })}>Remove objective and alerts</button>
              <button type="button" className="button" onClick={() => setRemoving(false)}>Keep it</button>
            </>
          ) : <button type="button" className="button" onClick={() => setRemoving(true)}>Remove</button>}
        </div>
      </form>
      <Problem error={change.error ?? remove.error} />
    </section>
  );
}
