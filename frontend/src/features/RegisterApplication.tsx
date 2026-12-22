import type { FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { Field, Loaded, Problem, SLUG, Title } from "../components/ui";
import type { Application, Me } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";
import { useTeams } from "./Teams";

export function RegisterApplication({ me }: { me: Me }) {
  const navigate = useNavigate();
  const teams = useTeams();
  const submit = useSubmit<Application>([["applications"], ["dashboard"]], (app) =>
    void navigate(`/applications/${app.id}`),
  );
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(event.currentTarget));
    submit.mutate({ path: "/applications", method: "POST", body });
  };
  return (
    <>
      <Title>Register an application</Title>
      <Loaded query={teams}>
        {(all) => {
          const own = all.filter((team) => can(me, "catalog.write", team.id));
          if (!own.length) {
            return <p>An application belongs to a team, and you are not in one. Ask an administrator to add you.</p>;
          }
          return (
            <form onSubmit={send} className="max-w-lg space-y-5">
              <Field label="Name">{(id) => <input id={id} name="name" className="field" required maxLength={100} />}</Field>
              <Field label="Identifier" hint="Used in repository and namespace names, for example payments-api. It cannot be changed later.">
                {(id, hint) => <input id={id} aria-describedby={hint} name="slug" className="field font-mono" {...SLUG} />}
              </Field>
              <Field label="Owning team">
                {(id) => (
                  <select id={id} name="owner_team_id" className="field">
                    {own.map((team) => <option key={team.id} value={team.id}>{team.name}</option>)}
                  </select>
                )}
              </Field>
              <Field label="Description (optional)">
                {(id) => <textarea id={id} name="description" className="field" rows={3} maxLength={1000} />}
              </Field>
              <Problem error={submit.error} />
              <div className="flex items-center gap-4">
                <button className="button primary" disabled={submit.isPending}>
                  {submit.isPending ? "Registering…" : "Register application"}
                </button>
                <Link to="/applications" className="link">Cancel</Link>
              </div>
            </form>
          );
        }}
      </Loaded>
    </>
  );
}
