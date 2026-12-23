import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { Empty, Field, Loaded, Problem, SLUG, Table, Title } from "../components/ui";
import { can } from "../lib/session";
import { get, type Application, type Me, type Page, type Service } from "../lib/api";
import { useSubmit } from "../lib/useSubmit";

type Value = string | number;
type Choice = {
  name: string; title: string; description: string; default: Value;
  options: Value[] | null; minimum: number | null; maximum: number | null;
};
type Module = { id: string; name: string; description: string; fields: Choice[] };
type Modules = { available: boolean; items: Module[] };
type Change = { resource: string; action: string; fields: string[] };
type Action = "create" | "change" | "repair" | "delete";
type Resource = {
  id: string; service_id: string; service: string; environment: string; module: string; name: string;
  inputs: Record<string, Value>;
  status: "requested" | "changing" | "ready" | "failed";
  connection: { host: string; port: number; database: string; secret: { namespace: string; name: string } } | null;
  drift: Change[] | null;
  checked_at: string | null;
  active_request_id: string | null;
  actions: Action[];
};
type Status = "planning" | "awaiting_approval" | "approved" | "applying" | "applied" | "failed" | "rejected" | "cancelled" | "stale";
type Request = {
  id: string; resource_id: string; service_id: string; service: string; environment: string; module: string; name: string;
  action: Action; status: Status;
  inputs: Record<string, Value>;
  old_inputs: Record<string, Value> | null;
  plan: Change[] | null;
  destructive: boolean;
  message: string | null;
  note: string;
  comment: string;
  requested_by: string;
  decided_by: string | null;
  created_at: string;
  finished_at: string | null;
  replaces_id: string | null;
  actions: ("decide" | "cancel")[];
};

const REQUESTS: Record<Status, [string, string]> = {
  planning: ["text-warn", "Planning"],
  awaiting_approval: ["text-warn", "Waiting for approval"],
  approved: ["text-warn", "Approved"],
  applying: ["text-warn", "Applying"],
  applied: ["text-good", "Done"],
  failed: ["text-bad", "Failed"],
  rejected: ["text-bad", "Rejected"],
  cancelled: ["text-muted", "Cancelled"],
  stale: ["text-muted", "Planned again"],
};
const RESOURCES: Record<Resource["status"], [string, string]> = {
  requested: ["text-warn", "Requested"],
  changing: ["text-warn", "Changing"],
  ready: ["text-good", "Ready"],
  failed: ["text-bad", "Unfinished"],
};
const DOES: Record<string, string> = { create: "Create", update: "Change", delete: "Delete", replace: "Delete and create again" };
const WANTS: Record<Action, string> = { create: "Create", change: "Change", repair: "Repair", delete: "Delete" };

function State({ of: [color, label] }: { of: [string, string] }) {
  return <span className={`${color} font-medium`}>{label}</span>;
}

const useModules = () => useQuery({ queryKey: ["modules"], queryFn: () => get<Modules>("/infrastructure/modules"), staleTime: 300_000 });

function Inputs({ values, fields, old }: { values: Record<string, Value>; fields: Choice[]; old?: Record<string, Value> | null }) {
  return (
    <ul className="text-sm">
      {fields.map(({ name, title }) => (
        <li key={name}>{title}: {old && old[name] !== values[name] && <><del className="text-muted">{old[name]}</del> → </>}{values[name]}</li>
      ))}
    </ul>
  );
}

export function Infrastructure({ me }: { me: Me }) {
  const modules = useModules();
  const resources = useQuery({ queryKey: ["infrastructure"], queryFn: () => get<Resource[]>("/infrastructure/resources"), refetchInterval: 15_000 });
  const requests = useQuery({ queryKey: ["infrastructure-requests"], queryFn: () => get<Page<Request>>("/infrastructure/requests"), refetchInterval: 15_000 });
  return (
    <Loaded query={modules}>
      {({ available, items }) => (
        <>
          <Title action={available && can(me, "catalog.write") && <Link to="/infrastructure/new" className="button primary">Request something</Link>}>Infrastructure</Title>
          {!available && <p role="status" className="border-warn mb-6 border-l-4 py-1 pl-3">Requests are switched off, because the part that runs Terraform is not set up.</p>}
          <Loaded query={resources}>
            {(found) => found.length ? <Resources items={found} modules={items} /> : <Empty>No databases, caches or storage yet.</Empty>}
          </Loaded>
          <h2 className="mt-10 mb-3">Latest requests</h2>
          <Loaded query={requests}>
            {(page) => page.items.length ? (
              <Table head={["Request", "For", "Result", "Requested by", "When"]}>
                {page.items.map((item) => (
                  <tr key={item.id}>
                    <td><Link to={`/infrastructure/requests/${item.id}`} className="link">{WANTS[item.action]} {item.name}</Link></td>
                    <td>{item.service}, {item.environment}</td>
                    <td><State of={REQUESTS[item.status]} /></td>
                    <td className="break-all">{item.requested_by}</td>
                    <td className="whitespace-nowrap">{new Date(item.created_at).toLocaleString()}</td>
                  </tr>
                ))}
              </Table>
            ) : <Empty>Nothing has been requested yet.</Empty>}
          </Loaded>
        </>
      )}
    </Loaded>
  );
}

function Resources({ items, modules }: { items: Resource[]; modules: Module[] }) {
  const navigate = useNavigate();
  const [deleting, setDeleting] = useState("");
  const submit = useSubmit<Request>([["infrastructure"], ["infrastructure-requests"]], (made) => void navigate(`/infrastructure/requests/${made.id}`));
  const ask = (item: Resource, action: Action) => submit.mutate({ path: "/infrastructure/requests", method: "POST", body: { action, resource_id: item.id } });
  return (
    <>
      <Problem error={submit.error} />
      <Table head={["Name", "Service", "State", "Settings", "Connection", ""]}>
        {items.map((item) => {
          const module = modules.find((m) => m.id === item.module);
          return (
            <tr key={item.id}>
              <td><span className="font-medium">{item.name}</span><div className="text-muted text-sm">{module?.name}</div></td>
              <td>{item.service}<div className="text-muted text-sm">{item.environment}</div></td>
              <td>
                <State of={RESOURCES[item.status]} />
                {item.drift && <div className="text-bad text-sm">Changed outside the platform: {item.drift.map((d) => d.resource).join(", ")}</div>}
                {item.checked_at && <div className="text-muted text-sm">Compared {new Date(item.checked_at).toLocaleString()}</div>}
              </td>
              <td><Inputs values={item.inputs} fields={module?.fields ?? []} /></td>
              <td className="font-mono text-xs break-all">
                {item.connection ? <>{item.connection.host}:{item.connection.port}<div>{item.connection.database}</div><div className="text-muted">Secret {item.connection.secret.name}</div></> : "–"}
              </td>
              <td className="space-y-2 whitespace-nowrap">
                {item.active_request_id && <Link to={`/infrastructure/requests/${item.active_request_id}`} className="link">Open request</Link>}
                {deleting === item.id ? (
                  <>
                    <button className="button" disabled={submit.isPending} onClick={() => ask(item, "delete")}>Request deletion</button>{" "}
                    <button className="button" onClick={() => setDeleting("")}>Keep it</button>
                  </>
                ) : (
                  <>
                    {item.actions.includes("repair") && <button className="button" disabled={submit.isPending} onClick={() => ask(item, "repair")}>Repair</button>}{" "}
                    {item.actions.includes("change") && <Link to={`/infrastructure/new?resource=${item.id}`} className="button">Change</Link>}{" "}
                    {item.actions.includes("delete") && <button className="button" onClick={() => setDeleting(item.id)}>Delete</button>}
                  </>
                )}
              </td>
            </tr>
          );
        })}
      </Table>
    </>
  );
}

export function NewInfrastructure() {
  const [params] = useSearchParams();
  const id = params.get("resource");
  const modules = useModules();
  const resources = useQuery({ queryKey: ["infrastructure"], queryFn: () => get<Resource[]>("/infrastructure/resources"), enabled: !!id });
  return (
    <Loaded query={modules}>
      {({ items }) => {
        if (!id) return <><Title>Request infrastructure</Title><RequestForm modules={items} /></>;
        return (
          <Loaded query={resources}>
            {(all) => {
              const old = all.find((r) => r.id === id);
              if (!old) return <p>This does not exist, or you cannot access it.</p>;
              return <><Title>Change {old.name}</Title><RequestForm modules={items.filter((m) => m.id === old.module)} old={old} /></>;
            }}
          </Loaded>
        );
      }}
    </Loaded>
  );
}

function RequestForm({ modules, old }: { modules: Module[]; old?: Resource }) {
  const navigate = useNavigate();
  const [chosen, setChosen] = useState(modules[0]!.id);
  const [application, setApplication] = useState("");
  const module = modules.find((m) => m.id === chosen)!;
  const applications = useQuery({ queryKey: ["applications", "all"], queryFn: () => get<Page<Application>>("/applications?limit=100"), enabled: !old });
  const services = useQuery({
    queryKey: ["application", application], enabled: !!application,
    queryFn: () => get<Application & { services: Service[] }>(`/applications/${application}`),
  });
  const submit = useSubmit<Request>([["infrastructure"], ["infrastructure-requests"]], (made) => void navigate(`/infrastructure/requests/${made.id}`));
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name));
    const inputs = Object.fromEntries(module.fields.map((f) => [f.name, typeof f.default === "number" ? Number(text(f.name)) : text(f.name)]));
    const target = old
      ? { action: "change", resource_id: old.id }
      : { action: "create", service_id: text("service"), environment: text("environment"), module: module.id, name: text("name") };
    submit.mutate({ path: "/infrastructure/requests", method: "POST", body: { ...target, inputs, note: text("note") } });
  };
  return (
    <form onSubmit={send} className="max-w-lg space-y-5">
      {!old && (
        <>
          <Field label="Type" hint={module.description}>
            {(id, hint) => (
              <select id={id} aria-describedby={hint} className="field" value={chosen} onChange={(e) => setChosen(e.target.value)}>
                {modules.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
              </select>
            )}
          </Field>
          <Field label="Application">
            {(id) => (
              <select id={id} className="field" required value={application} onChange={(e) => setApplication(e.target.value)}>
                <option value="">Choose one</option>
                {applications.data?.items.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
              </select>
            )}
          </Field>
          <Problem error={applications.error ?? services.error} />
          <Field label="Service" hint="Only this service will be able to connect.">
            {(id, hint) => (
              <select id={id} aria-describedby={hint} name="service" className="field" required disabled={!services.data}>
                {services.data?.services.map((s) => <option key={s.id} value={s.id}>{s.slug}</option>)}
              </select>
            )}
          </Field>
          <Field label="Environment">
            {(id) => <select id={id} name="environment" className="field">{["dev", "staging", "production"].map((e) => <option key={e}>{e}</option>)}</select>}
          </Field>
          <Field label="Name" hint="Lowercase letters, digits and hyphens. It cannot change later.">
            {(id, hint) => <input id={id} aria-describedby={hint} name="name" className="field" {...SLUG} minLength={3} maxLength={30} />}
          </Field>
        </>
      )}
      {module.fields.map((field) => (
        <Field key={`${module.id}-${field.name}`} label={field.title} hint={field.description}>
          {(id, hint) => field.options ? (
            <select id={id} aria-describedby={hint} name={field.name} className="field" defaultValue={old?.inputs[field.name] ?? field.default}>
              {field.options.map((o) => <option key={o}>{o}</option>)}
            </select>
          ) : (
            <input id={id} aria-describedby={hint} name={field.name} className="field" type="number" required step={1} min={old?.inputs[field.name] ?? field.minimum ?? undefined} max={field.maximum ?? undefined} defaultValue={old?.inputs[field.name] ?? field.default} />
          )}
        </Field>
      ))}
      <Field label="Why?">{(id) => <input id={id} name="note" className="field" maxLength={500} />}</Field>
      <Problem error={submit.error} />
      <button className="button primary" disabled={submit.isPending}>Make a plan</button>
      <p className="text-muted text-sm">Nothing changes until someone else has seen the plan and approved it.</p>
    </form>
  );
}

export function InfrastructureRequest() {
  const { id = "" } = useParams();
  const modules = useModules();
  const query = useQuery({
    queryKey: ["infrastructure-request", id],
    queryFn: () => get<Request>(`/infrastructure/requests/${id}`),
    refetchInterval: (q) => (q.state.data?.finished_at ? false : 3_000),
  });
  return (
    <Loaded query={query}>
      {(item) => {
        const module = modules.data?.items.find((m) => m.id === item.module);
        return (
          <>
            <Title>{WANTS[item.action]} {item.name}</Title>
            <p className="mb-2" role="status"><State of={REQUESTS[item.status]} /></p>
            {item.message && <p className={`${item.status === "failed" ? "border-bad" : "border-line"} mb-4 max-w-prose border-l-4 py-1 pl-3 break-words`}>{item.message}</p>}
            <dl className="[&_dt]:text-muted grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]">
              <dt>Type</dt><dd>{module?.name ?? item.module}</dd>
              <dt>For</dt><dd>{item.service} in {item.environment}</dd>
              <dt>Settings</dt><dd><Inputs values={item.inputs} old={item.old_inputs} fields={module?.fields ?? []} /></dd>
              <dt>Requested by</dt><dd>{item.requested_by}{item.note && `: ${item.note}`}</dd>
              {item.decided_by && <><dt>{item.status === "rejected" ? "Rejected by" : "Approved by"}</dt><dd>{item.decided_by}{item.comment && `: ${item.comment}`}</dd></>}
              {item.replaces_id && <><dt>Replaces</dt><dd><Link to={`/infrastructure/requests/${item.replaces_id}`} className="link">An earlier plan that no longer fits</Link></dd></>}
            </dl>
            {item.plan && (
              <section className="mt-8">
                <h2 className="mb-3">Plan</h2>
                {item.plan.length ? (
                  <Table head={["What happens", "To", "Changed parts"]}>
                    {item.plan.map((change, i) => (
                      <tr key={i} className={change.action === "delete" || change.action === "replace" ? "text-bad font-medium" : ""}>
                        <td>{DOES[change.action] ?? change.action}</td>
                        <td>{change.resource}</td>
                        <td>{change.fields.join(", ") || "–"}</td>
                      </tr>
                    ))}
                  </Table>
                ) : <Empty>Nothing needed to change.</Empty>}
              </section>
            )}
            <Decide key={item.status} item={item} />
          </>
        );
      }}
    </Loaded>
  );
}

function Decide({ item }: { item: Request }) {
  const submit = useSubmit<Request>([["infrastructure-request", item.id], ["infrastructure"], ["infrastructure-requests"]]);
  const decide = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const button = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement;
    const form = new FormData(event.currentTarget);
    submit.mutate({
      path: `/infrastructure/requests/${item.id}/decision`, method: "POST",
      body: { decision: button.value, comment: form.get("comment"), ...(form.get("confirm") ? { confirm: form.get("confirm") } : {}) },
    });
  };
  if (!item.actions.length) return null;
  return (
    <div className="mt-8 space-y-4">
      {item.actions.includes("decide") && (
        <form onSubmit={decide} className="max-w-lg space-y-3">
          {item.destructive && (
            <Field label={`Type ${item.name} to confirm`} hint="This plan deletes or replaces something. Its data cannot be brought back.">
              {(id, hint) => <input id={id} aria-describedby={hint} name="confirm" className="field" autoComplete="off" spellCheck={false} />}
            </Field>
          )}
          <Field label="Comment">{(id) => <input id={id} name="comment" className="field" maxLength={500} />}</Field>
          <div className="flex gap-3">
            <button className="button primary" value="approved" disabled={submit.isPending}>Approve this plan</button>
            <button className="button" value="rejected" disabled={submit.isPending}>Reject</button>
          </div>
        </form>
      )}
      {item.actions.includes("cancel") && (
        <button className="button" disabled={submit.isPending} onClick={() => submit.mutate({ path: `/infrastructure/requests/${item.id}/cancel`, method: "POST" })}>Cancel request</button>
      )}
      <Problem error={submit.error} />
    </div>
  );
}
