import { keepPreviousData, useInfiniteQuery } from "@tanstack/react-query";
import { useDeferredValue, useState } from "react";
import { Link } from "react-router";
import { Empty, Loaded, Status, Table, Title } from "../components/ui";
import { get, type Application, type Me, type Page } from "../lib/api";
import { can } from "../lib/session";
import { teamName, useTeams } from "./Teams";

export function Catalog({ me }: { me: Me }) {
  const [text, setText] = useState("");
  const search = useDeferredValue(text.trim());
  const teams = useTeams();
  const query = useInfiniteQuery({
    queryKey: ["applications", search],
    queryFn: ({ pageParam }) =>
      get<Page<Application>>(`/applications?${new URLSearchParams({ q: search, ...(pageParam && { cursor: pageParam }) })}`),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData,
  });
  const mayRegister = can(me, "catalog.write");
  return (
    <>
      <Title action={mayRegister && <Link to="/applications/new" className="button primary">Register application</Link>}>
        Applications
      </Title>
      <label className="mb-5 block max-w-sm">
        <span className="mb-1 block font-medium">Search by name</span>
        <input type="search" className="field" value={text} maxLength={100} onChange={(e) => setText(e.target.value)} />
      </label>
      <Loaded query={query}>
        {({ pages }) => {
          const items = pages.flatMap((page) => page.items);
          if (!items.length) {
            return (
              <Empty>
                {search
                  ? `No application matches “${search}”.`
                  : "No applications yet. Once your team registers one, it appears here."}
              </Empty>
            );
          }
          return (
            <>
              <Table head={["Application", "Team", "Status"]}>
                {items.map((app) => (
                  <tr key={app.id}>
                    <td>
                      <Link to={`/applications/${app.id}`} className="link font-medium">{app.name}</Link>
                      <div className="text-muted font-mono text-sm">{app.slug}</div>
                    </td>
                    <td>{teamName(teams.data, app.owner_team_id)}</td>
                    <td><Status value={app.status} /></td>
                  </tr>
                ))}
              </Table>
              {query.hasNextPage && (
                <button className="button mt-4" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
                  Show more
                </button>
              )}
            </>
          );
        }}
      </Loaded>
    </>
  );
}
