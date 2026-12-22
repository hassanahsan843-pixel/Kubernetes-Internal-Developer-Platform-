import { ServiceEnvironments } from "./Environments";
import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { Empty, Field, Loaded, Problem, SLUG, Status, Table, Title } from "../components/ui";
import { call, type Application, type Me, type Service, type Upgrade } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";
import { teamName, useTeams } from "./Teams";

type Detail = Application & { services: Service[] };
const RUNTIMES = { python: "Python", nodejs: "Node.js", java: "Java", static: "Static site" };

export function ApplicationDetails({ me }: { me: Me }) {
  const { id = "" } = useParams();
  const [editing, setEditing] = useState<{ app: Detail; etag: string } | null>(null);
  const [adding, setAdding] = useState(false);
  const teams = useTeams();
  const query = useQuery({
    queryKey: ["application", id],
    queryFn: () => call<Detail>(`/applications/${encodeURIComponent(id)}`),
    refetchInterval: (q) => (q.state.data?.data.status === "registering" || q.state.data?.data.services.some((s) => s.upgrade?.status === "running") ? 2_000 : 30_000),
  });
  return (
    <Loaded query={query}>
      {({ data: app, etag }) => {
        const mayEdit = can(me, "catalog.write", app.owner_team_id);
        return (
          <>
            <Title action={mayEdit && !editing && <button className="button" onClick={() => setEditing({ app, etag })}>Edit details</button>}>
              {app.name}
            </Title>
            {editing ? (
              // Keeps the version the person started from, so background refreshes cannot hide a conflict.
              <EditForm app={editing.app} etag={editing.etag} close={() => setEditing(null)} />
            ) : (
              <>
                {app.description && <p className="mb-5 max-w-prose whitespace-pre-line">{app.description}</p>}
                <dl className="grid max-w-lg grid-cols-[8rem_1fr] gap-y-2 [&_dt]:text-muted">
                  <dt>Status</dt><dd><Status value={app.status} /></dd>
                  <dt>Team</dt><dd>{teamName(teams.data, app.owner_team_id)}</dd>
                  <dt>Identifier</dt><dd className="font-mono">{app.slug}</dd>
                </dl>
              </>
            )}
            <div className="mt-10 mb-3 flex flex-wrap items-center justify-between gap-3">
              <h2>Services</h2>
              {mayEdit && !adding && (
                <div className="flex flex-wrap gap-3">
                  <Link to={`/applications/${app.id}/create`} className="button primary">Create from template</Link>
                  <button className="button" onClick={() => setAdding(true)}>Add existing service</button>
                </div>
              )}
            </div>
            {adding && <ServiceForm app={app} close={() => setAdding(false)} />}
            {app.services.length ? (
              <Table head={["Service", "Runtime", "Tier", "Template", "Environments", "Repository"]}>
                {app.services.map((service) => (
                  <tr key={service.id}>
                    <td className="font-mono">{service.slug}</td>
                    <td>{RUNTIMES[service.runtime as keyof typeof RUNTIMES]}</td>
                    <td>{service.tier}</td>
                    <td><TemplateCell appId={app.id} service={service} mayEdit={mayEdit} /></td>
                    <td><ServiceEnvironments service={service.id} /></td>
                    <td className="space-x-4">
                      {service.repository_url && <a href={service.repository_url} className="link" aria-label={`Repository of ${service.slug}`}>Open</a>}
                      {service.creation_id && <Link to={`/creations/${service.creation_id}`} className="link" aria-label={`Creation progress of ${service.slug}`}>Progress</Link>}
                      {!service.repository_url && !service.creation_id && "Not linked"}
                    </td>
                  </tr>
                ))}
              </Table>
            ) : (
              <Empty>This application has no services yet.</Empty>
            )}
          </>
        );
      }}
    </Loaded>
  );
}

function TemplateCell({ appId, service, mayEdit }: { appId: string; service: Service; mayEdit: boolean }) {
  const start = useSubmit<Upgrade>([["application", appId]]);
  const { template, upgrade } = service;
  if (!template) return "None";
  const outdated = template.version !== template.newest_version;
  const current = outdated && upgrade?.to_version === template.newest_version ? upgrade : null;
  return (
    <div className="space-y-1">
      <div>{template.name} {template.version}</div>
      {!outdated && <div className="text-muted text-sm">Up to date</div>}
      {current?.status === "running" && <div role="status" className="text-warn">Preparing upgrade to {current.to_version}</div>}
      {current?.status === "failed" && <div className="text-bad max-w-xs">{current.error}</div>}
      {current?.status === "opened" && (
        <div>
          <a href={current.pull_request_url!} className="link">Review upgrade to {current.to_version}</a>
          {current.conflicts.length > 0 && <div className="text-warn">Conflicts in {current.conflicts.join(", ")}</div>}
        </div>
      )}
      {outdated && mayEdit && current?.status !== "running" && current?.status !== "opened" && (
        <button
          className="link"
          disabled={start.isPending}
          aria-label={`Upgrade ${service.slug} to ${template.newest_version}`}
          onClick={() => start.mutate({ path: `/services/${service.id}/template-upgrade`, method: "POST", body: { template_version_id: template.newest_version_id } })}
        >
          Upgrade to {template.newest_version}
        </button>
      )}
      <Problem error={start.error} />
    </div>
  );
}

function EditForm({ app, etag, close }: { app: Detail; etag: string; close: () => void }) {
  const submit = useSubmit<Application>([["application", app.id], ["applications"]], close);
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(event.currentTarget));
    submit.mutate({ path: `/applications/${app.id}`, method: "PATCH", body, ifMatch: etag });
  };
  return (
    <form onSubmit={send} className="max-w-lg space-y-5">
      <Field label="Name">{(id) => <input id={id} name="name" className="field" required maxLength={100} defaultValue={app.name} />}</Field>
      <Field label="Description">
        {(id) => <textarea id={id} name="description" className="field" rows={3} maxLength={1000} defaultValue={app.description} />}
      </Field>
      <Problem error={submit.error} />
      <div className="flex gap-3">
        <button className="button primary" disabled={submit.isPending}>Save changes</button>
        <button type="button" className="button" onClick={close}>Cancel</button>
      </div>
    </form>
  );
}

function ServiceForm({ app, close }: { app: Detail; close: () => void }) {
  const submit = useSubmit<Service>([["application", app.id]], close);
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget));
    submit.mutate({ path: `/applications/${app.id}/services`, method: "POST", body: { ...form, tier: Number(form.tier) } });
  };
  return (
    <form onSubmit={send} className="mb-8 max-w-lg space-y-5">
      <Field label="Service identifier" hint="For example payments-worker.">
        {(id, hint) => <input id={id} aria-describedby={hint} name="slug" className="field font-mono" {...SLUG} />}
      </Field>
      <Field label="Runtime">
        {(id) => (
          <select id={id} name="runtime" className="field">
            {Object.entries(RUNTIMES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        )}
      </Field>
      <Field label="Tier" hint="Tier 1 is the most critical.">
        {(id, hint) => (
          <select id={id} aria-describedby={hint} name="tier" className="field" defaultValue="3">
            {[1, 2, 3].map((tier) => <option key={tier}>{tier}</option>)}
          </select>
        )}
      </Field>
      <Problem error={submit.error} />
      <div className="flex gap-3">
        <button className="button primary" disabled={submit.isPending}>Add service</button>
        <button type="button" className="button" onClick={close}>Cancel</button>
      </div>
    </form>
  );
}
