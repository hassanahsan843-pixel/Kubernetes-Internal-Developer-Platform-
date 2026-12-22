import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { Empty, Field, Loaded, Problem, SLUG, Table, Title } from "../components/ui";
import { get, type Me, type Page, type Person, type Team, type User } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";

/** Follow every page. Meant for short administrative lists. */
export async function getAll<T>(path: string) {
  const items: T[] = [];
  let cursor = "";
  do {
    const page: Page<T> = await get(`${path}?limit=100${cursor && `&cursor=${cursor}`}`);
    items.push(...page.items);
    cursor = page.next_cursor ?? "";
  } while (cursor);
  return items;
}

export const useTeams = () => useQuery({ queryKey: ["teams"], queryFn: () => getAll<Team>("/teams") });
export const useUsers = (enabled = true) =>
  useQuery({ queryKey: ["users"], queryFn: () => getAll<User>("/users"), enabled });

export const teamName = (teams: Team[] | undefined, id: string) =>
  teams?.find((team) => team.id === id)?.name ?? "Unknown team";

export function Teams({ me }: { me: Me }) {
  const teams = useTeams();
  const [creating, setCreating] = useState(false);
  const mayManage = can(me, "access.manage");
  return (
    <>
      <Title action={mayManage && !creating && <button className="button primary" onClick={() => setCreating(true)}>Create team</button>}>
        Teams
      </Title>
      {creating && <TeamForm close={() => setCreating(false)} />}
      <Loaded query={teams}>
        {(items) =>
          items.length ? (
            <Table head={["Team", "Cost center"]}>
              {items.map((team) => (
                <tr key={team.id}>
                  <td>
                    <Link to={`/teams/${team.id}`} className="link font-medium">{team.name}</Link>
                    <div className="text-muted font-mono text-sm">{team.slug}</div>
                  </td>
                  <td>{team.cost_center ?? "Not set"}</td>
                </tr>
              ))}
            </Table>
          ) : (
            <Empty>{mayManage ? "No teams yet. Create one to start registering applications." : "You are not in a team yet."}</Empty>
          )
        }
      </Loaded>
    </>
  );
}

function TeamForm({ close }: { close: () => void }) {
  const submit = useSubmit<Team>([["teams"]], close);
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget));
    submit.mutate({ path: "/teams", method: "POST", body: { ...form, cost_center: form.cost_center || null } });
  };
  return (
    <form onSubmit={send} className="mb-8 max-w-lg space-y-5">
      <Field label="Name">{(id) => <input id={id} name="name" className="field" required maxLength={100} />}</Field>
      <Field label="Identifier" hint="For example payments.">
        {(id, hint) => <input id={id} aria-describedby={hint} name="slug" className="field font-mono" {...SLUG} />}
      </Field>
      <Field label="Cost center (optional)">{(id) => <input id={id} name="cost_center" className="field" maxLength={40} />}</Field>
      <Problem error={submit.error} />
      <div className="flex gap-3">
        <button className="button primary" disabled={submit.isPending}>Create team</button>
        <button type="button" className="button" onClick={close}>Cancel</button>
      </div>
    </form>
  );
}

export function TeamPage({ me }: { me: Me }) {
  const { id = "" } = useParams();
  const mayManage = can(me, "access.manage");
  const teams = useTeams();
  const users = useUsers(mayManage);
  const [removing, setRemoving] = useState("");
  const key = ["members", id];
  const members = useQuery({ queryKey: key, queryFn: () => get<Person[]>(`/teams/${encodeURIComponent(id)}/members`) });
  const change = useSubmit([key], () => setRemoving(""));
  const add = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const user = new FormData(event.currentTarget).get("user");
    change.mutate({ path: `/teams/${id}/members/${user}`, method: "PUT" });
  };
  return (
    <Loaded query={members}>
      {(people) => {
        const others = users.data?.filter((user) => !people.some((person) => person.id === user.id)) ?? [];
        return (
          <>
            <Title>{teamName(teams.data, id)}</Title>
            <Problem error={change.error ?? users.error} />
            {mayManage && others.length > 0 && (
              <form onSubmit={add} className="mb-6 flex max-w-lg items-end gap-3">
                <div className="grow">
                  <Field label="Add a member">
                    {(field) => (
                      <select id={field} name="user" className="field">
                        {others.map((user) => <option key={user.id} value={user.id}>{user.name} ({user.email})</option>)}
                      </select>
                    )}
                  </Field>
                </div>
                <button className="button" disabled={change.isPending}>Add</button>
              </form>
            )}
            {people.length ? (
              <Table head={["Member", "Email", ...(mayManage ? ["Actions"] : [])]}>
                {people.map((person) => (
                  <tr key={person.id}>
                    <td>{person.name}</td>
                    <td>{person.email}</td>
                    {mayManage && (
                      <td>
                        {removing === person.id ? (
                          <span className="flex gap-3">
                            <button className="button text-bad" disabled={change.isPending} onClick={() => change.mutate({ path: `/teams/${id}/members/${person.id}`, method: "DELETE" })}>
                              Remove {person.name}
                            </button>
                            <button className="button" onClick={() => setRemoving("")}>Keep</button>
                          </span>
                        ) : (
                          <button className="link" aria-label={`Remove ${person.name}`} onClick={() => setRemoving(person.id)}>Remove</button>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </Table>
            ) : (
              <Empty>This team has no members.</Empty>
            )}
          </>
        );
      }}
    </Loaded>
  );
}
