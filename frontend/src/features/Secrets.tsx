import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { Empty, Field, Loaded, Problem, Table, Title } from "../components/ui";
import { get } from "../lib/api";
import { useSubmit } from "../lib/useSubmit";

type Secret = { name: string; version: number; changed_by: string; changed_at: string; in_use: number | null };
type Secrets = { service: string; can_change: boolean; items: Secret[] };

/** What the running release has, compared with what the next one gets. */
const inUse = ({ in_use, version }: Secret) => (in_use === version ? "Yes" : in_use ? `Still version ${in_use}` : "Not yet");

export function SecretsPage() {
  const { id = "", environment = "" } = useParams();
  const path = `/services/${id}/environments/${environment}/secrets`;
  const key = ["secrets", id, environment];
  const query = useQuery({ queryKey: key, queryFn: () => get<Secrets>(path) });
  const remove = useSubmit([key]);
  return (
    <Loaded query={query}>
      {({ service, can_change, items }) => (
        <>
          <Title>Secrets of {service} in {environment}</Title>
          <p className="mb-6 max-w-prose">
            The service gets each one as an environment variable. Nobody can read a value here again. A change reaches
            the service with its next <Link to={`/services/${id}/environments/${environment}`} className="link">release</Link>.
          </p>
          {items.length === 0 ? <Empty>This service has no secrets here.</Empty> : (
            <Table head={["Name", "Version", "In use", "Changed", ...(can_change ? ["Actions"] : [])]}>
              {items.map((item) => (
                <tr key={item.name}>
                  <td className="font-mono text-sm">{item.name}</td>
                  <td className="tabular-nums">{item.version}</td>
                  <td className={item.in_use === item.version ? "" : "text-warn"}>{inUse(item)}</td>
                  <td>{new Date(item.changed_at).toLocaleString()}<div className="text-muted text-sm">{item.changed_by}</div></td>
                  {can_change && (
                    <td>
                      <button className="link" disabled={remove.isPending} aria-label={`Remove ${item.name}`} onClick={() => remove.mutate({ path: `${path}/${item.name}`, method: "DELETE" })}>Remove</button>
                    </td>
                  )}
                </tr>
              ))}
            </Table>
          )}
          <Problem error={remove.error} />
          {can_change && <SetSecret path={path} refresh={key} />}
        </>
      )}
    </Loaded>
  );
}

function SetSecret({ path, refresh }: { path: string; refresh: string[] }) {
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const submit = useSubmit([refresh], () => {
    setName("");
    setValue("");
    submit.reset(); // so the value does not stay in the memory of the page
  });
  const send = (event: FormEvent) => {
    event.preventDefault();
    submit.mutate({ path: `${path}/${name}`, method: "PUT", body: { value } });
  };
  return (
    <form onSubmit={send} className="mt-10 max-w-lg space-y-5">
      <h2>Add or replace a secret</h2>
      <Field label="Name" hint="Capital letters, digits and underscores, like PAYMENT_API_KEY.">
        {(id, hint) => <input id={id} aria-describedby={hint} className="field font-mono" required pattern="[A-Z][A-Z0-9_]{1,63}" autoComplete="off" value={name} onChange={(event) => setName(event.target.value)} />}
      </Field>
      <Field label="Value">
        {(id) => <textarea id={id} className="field font-mono" rows={3} required maxLength={16384} spellCheck={false} autoComplete="off" value={value} onChange={(event) => setValue(event.target.value)} />}
      </Field>
      <Problem error={submit.error} />
      <button className="button primary" disabled={submit.isPending}>Save</button>
    </form>
  );
}
