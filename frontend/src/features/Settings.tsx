import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Empty, Loaded, Problem, Table, Title } from "../components/ui";
import { get, ROLES, type Me, type User } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";
import { useUsers } from "./Teams";

const names = (roles: string[]) => roles.map((role) => ROLES[role] ?? role).join(", ") || "No role";

export function Settings({ me }: { me: Me }) {
  return (
    <>
      <Title>Settings</Title>
      <dl className="grid max-w-lg grid-cols-[8rem_1fr] gap-y-2 [&_dt]:text-muted">
        <dt>Signed in as</dt><dd>{me.email}</dd>
        <dt>Your roles</dt><dd>{names(me.roles)}</dd>
      </dl>
      {can(me, "access.manage") && <Users />}
      {can(me, "jobs.manage") && <FailedJobs />}
    </>
  );
}

function Users() {
  const users = useUsers();
  const [editing, setEditing] = useState("");
  return (
    <section className="mt-10">
      <h2 className="mb-3">Users and roles</h2>
      <Loaded query={users}>
        {(items) => (
          <Table head={["User", "Roles", "Actions"]}>
            {items.map((user) => (
              <tr key={user.id}>
                <td>{user.name}<div className="text-muted text-sm">{user.email}</div></td>
                <td>{editing === user.id ? <RolesForm user={user} close={() => setEditing("")} /> : names(user.roles)}</td>
                <td>
                  {editing !== user.id && (
                    <button className="link" aria-label={`Change roles of ${user.name}`} onClick={() => setEditing(user.id)}>Change</button>
                  )}
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Loaded>
    </section>
  );
}

function RolesForm({ user, close }: { user: User; close: () => void }) {
  const submit = useSubmit([["users"], ["me"]], close);
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const roles = new FormData(event.currentTarget).getAll("role");
    submit.mutate({ path: `/users/${user.id}/roles`, method: "PUT", body: { roles } });
  };
  return (
    <form onSubmit={send} className="space-y-3">
      <fieldset>
        <legend className="sr-only">Roles of {user.name}</legend>
        {Object.entries(ROLES).map(([role, label]) => (
          <label key={role} className="flex items-center gap-2 py-1">
            <input type="checkbox" name="role" value={role} defaultChecked={user.roles.includes(role)} className="size-4" />
            {label}
          </label>
        ))}
      </fieldset>
      <Problem error={submit.error} />
      <div className="flex gap-3">
        <button className="button primary" disabled={submit.isPending}>Save roles</button>
        <button type="button" className="button" onClick={close}>Cancel</button>
      </div>
    </form>
  );
}

type Job = { id: number; task: string; attempts: number; failed_at: string | null };

function FailedJobs() {
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: () => get<Job[]>("/jobs/failed") });
  const retry = useSubmit([["jobs"]]);
  return (
    <section className="mt-10">
      <h2 className="mb-3">Failed background jobs</h2>
      <Problem error={retry.error} />
      <Loaded query={jobs}>
        {(items) =>
          items.length ? (
            <Table head={["Job", "Failed", "Attempts", "Actions"]}>
              {items.map((job) => (
                <tr key={job.id}>
                  <td className="font-mono">{job.task} {job.id}</td>
                  <td>{job.failed_at ? new Date(job.failed_at).toLocaleString() : "Unknown"}</td>
                  <td>{job.attempts}</td>
                  <td>
                    <button className="link" disabled={retry.isPending} aria-label={`Retry job ${job.id}`} onClick={() => retry.mutate({ path: `/jobs/${job.id}/retry`, method: "POST" })}>Retry</button>
                  </td>
                </tr>
              ))}
            </Table>
          ) : (
            <Empty>No job has failed.</Empty>
          )
        }
      </Loaded>
    </section>
  );
}
