import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { Empty, Field, Loaded, Problem } from "../components/ui";
import { ApiError, get } from "../lib/api";
import { useSubmit } from "../lib/useSubmit";
import { DeploymentState, STRATEGIES, type Summary } from "./Deployments";

type Place = {
  service: string;
  can_deploy: boolean;
  halted_reason: string | null;
  active: Summary | null;
  known_good: Summary | null;
  builds: { id: string; commit_sha: string; title: string; verified_at: string | null }[];
  drift: { detected_at: string; message: string }[];
  warning: string | null;
  budget: "open" | "careful" | "blocked" | "unknown";
};
type Settings = {
  strategy: string;
  replicas: number;
  autoscaling: { enabled: boolean; min: number; max: number; cpu_percent: number };
  memory_mb: number;
  check: { path: string; expect: number | null };
  env: Record<string, string>;
};
type Config = { version: number; values: Partial<Settings>; effective: Settings; note: string; created_by: string | null; created_at: string | null };

/** Deploying one service to one environment, and the settings used for it. */
export function Release({ service, environment }: { service: string; environment: string }) {
  const base = `/services/${service}/environments/${environment}`;
  const query = useQuery({ queryKey: ["place", service, environment], queryFn: () => get<Place>(`${base}/deployment`), refetchInterval: 10_000 });
  return (
    <section aria-labelledby="release" className="mb-10">
      <h2 id="release" className="mb-3">Deploy</h2>
      <Loaded query={query}>
        {(place) => (
          <div className="space-y-4">
            {place.halted_reason && <Halted base={base} reason={place.halted_reason} mayClear={place.can_deploy} />}
            <p>
              {place.known_good ? (
                <>Last good version: <Link to={`/deployments/${place.known_good.id}`} className="link font-mono text-sm">{place.known_good.commit_sha.slice(0, 7)}</Link>, deployed {new Date(place.known_good.finished_at!).toLocaleString()}</>
              ) : "The platform has not deployed this service here yet."}{" "}
              <Link to={`/deployments?service=${service}`} className="link">All deployments</Link>
            </p>
            {place.active ? (
              <p role="status"><Link to={`/deployments/${place.active.id}`} className="link">A deployment is in progress</Link>: <DeploymentState state={place.active.state} /></p>
            ) : place.can_deploy && !place.halted_reason && <DeployForm service={service} environment={environment} place={place} />}
            <SettingsPanel base={base} />
            {place.drift.length > 0 && (
              <div>
                <h3 className="mb-2 font-medium">Changes made outside Git</h3>
                <ul className="space-y-1">
                  {place.drift.map((change) => <li key={change.detected_at}>{new Date(change.detected_at).toLocaleString()}: {change.message}</li>)}
                </ul>
              </div>
            )}
          </div>
        )}
      </Loaded>
    </section>
  );
}

function Halted({ base, reason, mayClear }: { base: string; reason: string; mayClear: boolean }) {
  const submit = useSubmit([["place"]]);
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit.mutate({ path: `${base}/resume`, method: "POST", body: { reason: new FormData(event.currentTarget).get("reason") } });
  };
  return (
    <div role="alert" className="border-bad max-w-prose border-l-4 py-1 pl-3">
      <p className="text-bad font-medium">Deployments are stopped here.</p>
      <p>{reason}</p>
      {mayClear && (
        <form onSubmit={send} className="mt-3 space-y-3">
          <Field label="What was done about it?">{(id) => <input id={id} name="reason" className="field" required minLength={3} maxLength={500} />}</Field>
          <button className="button" disabled={submit.isPending}>Allow deployments again</button>
          <Problem error={submit.error} />
        </form>
      )}
    </div>
  );
}

function DeployForm({ service, environment, place }: { service: string; environment: string; place: Place }) {
  const navigate = useNavigate();
  const submit = useSubmit<Summary>([["place"], ["deployments"]], (made) => void navigate(`/deployments/${made.id}`));
  const refused = submit.error instanceof ApiError ? submit.error.code : "";
  const needsReason = ["not_deployable", "error_budget_low", "error_budget_used_up"].includes(refused);
  if (!place.builds.length) return <Empty>There is no verified image to deploy. One appears here after a pipeline on the main branch passes.</Empty>;
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
    submit.mutate({
      path: "/deployments", method: "POST",
      body: { service_id: service, environment, artifact_id: form.build, note: form.note, override_reason: form.override || null },
    });
  };
  return (
    <form onSubmit={send} className="max-w-lg space-y-4">
      <Field label="Version">
        {(id) => (
          <select id={id} name="build" className="field">
            {place.builds.map((build) => <option key={build.id} value={build.id}>{build.commit_sha.slice(0, 7)} {build.title}</option>)}
          </select>
        )}
      </Field>
      <Field label="Note">{(id) => <input id={id} name="note" className="field" maxLength={500} />}</Field>
      {needsReason && (
        <Field label={refused === "not_deployable" ? "Reason to try a failed version again" : "Reason for an exception"} hint="Recorded in the audit log.">
          {(id, hint) => <input id={id} aria-describedby={hint} name="override" className="field" minLength={3} maxLength={500} />}
        </Field>
      )}
      {place.budget === "careful" && <p className="text-warn">Less than a quarter of the error budget is left, so this needs the canary strategy. <Link to="/objectives" className="link">Objectives</Link></p>}
      {place.budget === "blocked" && <p className="text-bad">The error budget is used up. Only a site reliability engineer can release a repair. <Link to="/objectives" className="link">Objectives</Link></p>}
      {place.warning && <p className="text-warn">{place.warning}</p>}
      <Problem error={submit.error} />
      <button className="button primary" disabled={submit.isPending}>Deploy to {environment}</button>
    </form>
  );
}

function SettingsPanel({ base }: { base: string }) {
  const query = useQuery({ queryKey: ["config", base], queryFn: () => get<{ can_edit: boolean; current: Config; history: Config[] }>(`${base}/config`) });
  const [editing, setEditing] = useState(false);
  return (
    <Loaded query={query}>
      {({ can_edit, current, history }) => {
        const { effective } = current;
        const scale = effective.autoscaling;
        const names = Object.entries(effective.env);
        if (editing) return <SettingsForm base={base} current={current} close={() => setEditing(false)} />;
        return (
          <div>
            <h3 className="mb-2 font-medium">Settings {current.version > 0 && <span className="text-muted font-normal">version {current.version}</span>}</h3>
            <dl className="[&_dt]:text-muted grid gap-x-6 gap-y-1 sm:grid-cols-[max-content_1fr]">
              <dt>Strategy</dt><dd>{STRATEGIES[effective.strategy]}</dd>
              <dt>Pods</dt><dd>{scale.enabled ? `${scale.min} to ${scale.max}, at ${scale.cpu_percent}% CPU` : effective.replicas}</dd>
              <dt>Memory limit</dt><dd>{effective.memory_mb} MB each</dd>
              <dt>Business check</dt><dd><span className="font-mono text-sm">{effective.check.path}</span> returns {effective.check.expect ?? "no server error"}</dd>
              <dt>Variables</dt><dd className="font-mono text-sm break-all">{names.length ? names.map(([name, value]) => <div key={name}>{name}={value}</div>) : "None"}</dd>
            </dl>
            {can_edit && <button className="button mt-3" onClick={() => setEditing(true)}>Change settings</button>}
            {history.length > 1 && (
              <details className="mt-3">
                <summary className="cursor-pointer">Earlier versions</summary>
                <ul className="mt-2 space-y-1">
                  {history.slice(1).map((old) => <li key={old.version}>Version {old.version} by {old.created_by}, {new Date(old.created_at!).toLocaleString()}{old.note && `: ${old.note}`} <Restore base={base} old={old} show={can_edit} /></li>)}
                </ul>
              </details>
            )}
          </div>
        );
      }}
    </Loaded>
  );
}

function Restore({ base, old, show }: { base: string; old: Config; show: boolean }) {
  const submit = useSubmit([["config", base], ["place"]]);
  if (!show) return null;
  return (
    <>
      <button className="link" disabled={submit.isPending} aria-label={`Use version ${old.version} again`} onClick={() => submit.mutate({ path: `${base}/config`, method: "POST", body: { values: old.values, note: `Restored from version ${old.version}` } })}>Use again</button>
      <Problem error={submit.error} />
    </>
  );
}

function SettingsForm({ base, current, close }: { base: string; current: Config; close: () => void }) {
  const { effective, values } = current;
  const [wrong, setWrong] = useState("");
  const submit = useSubmit<Config>([["config", base], ["place"]], close);
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
    const lines = form.env!.split("\n").map((line) => line.trim()).filter(Boolean);
    const bad = lines.find((line) => !line.includes("="));
    setWrong(bad ? `"${bad}" has no equals sign.` : "");
    if (bad) return;
    const env = Object.fromEntries(lines.map((line) => [line.slice(0, line.indexOf("=")).trim(), line.slice(line.indexOf("=") + 1)]));
    const next = {
      ...values, strategy: form.strategy, memory_mb: Number(form.memory), env,
      check: { path: form.path, expect: form.expect ? Number(form.expect) : null },
      ...(form.replicas ? { replicas: Number(form.replicas) } : {}),
      ...(form.max ? { autoscaling: { ...values.autoscaling, min: Number(form.min), max: Number(form.max) } } : {}),
    };
    submit.mutate({ path: `${base}/config`, method: "POST", body: { values: next, note: form.note } });
  };
  const number = (label: string, name: string, value: number, min: number, max: number) => (
    <Field label={label}>{(id) => <input id={id} name={name} type="number" className="field" required min={min} max={max} defaultValue={value} />}</Field>
  );
  return (
    <form onSubmit={send} className="max-w-lg space-y-4">
      <h3 className="font-medium">Change settings</h3>
      <Field label="Strategy" hint="Canary and blue-green check a release before everyone gets it.">
        {(id, hint) => (
          <select id={id} aria-describedby={hint} name="strategy" className="field" defaultValue={effective.strategy}>
            {Object.entries(STRATEGIES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        )}
      </Field>
      {effective.autoscaling.enabled ? (
        <>{number("Fewest pods", "min", effective.autoscaling.min, 2, 10)}{number("Most pods", "max", effective.autoscaling.max, 2, 10)}</>
      ) : number("Pods", "replicas", effective.replicas, 1, 10)}
      {number("Memory limit in MB", "memory", effective.memory_mb, 64, 1024)}
      <Field label="Business check path" hint="Requested many times during a release. It must not change anything.">
        {(id, hint) => <input id={id} aria-describedby={hint} name="path" className="field font-mono" required pattern="/[A-Za-z0-9._~\/\-]*" defaultValue={effective.check.path} />}
      </Field>
      <Field label="Status it must return" hint="Empty accepts anything except a server error.">
        {(id, hint) => <input id={id} aria-describedby={hint} name="expect" type="number" className="field" min={100} max={599} defaultValue={effective.check.expect ?? ""} />}
      </Field>
      <Field label="Variables" hint="One NAME=value per line. These are public in Git, so never put a secret here.">
        {(id, hint) => <textarea id={id} aria-describedby={hint} name="env" className="field font-mono" rows={4} defaultValue={Object.entries(effective.env).map(([name, value]) => `${name}=${value}`).join("\n")} />}
      </Field>
      <Field label="Note">{(id) => <input id={id} name="note" className="field" maxLength={200} />}</Field>
      <p className="text-muted">The next deployment uses these settings. Nothing changes until then.</p>
      {wrong && <p role="alert" className="text-bad">{wrong}</p>}
      <Problem error={submit.error} />
      <div className="flex gap-3">
        <button className="button primary" disabled={submit.isPending}>Save settings</button>
        <button type="button" className="button" onClick={close}>Cancel</button>
      </div>
    </form>
  );
}
