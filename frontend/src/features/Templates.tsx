import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Empty, Field, Loaded, Problem, Table, Title } from "../components/ui";
import { get, type Me } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";

export type Template = {
  id: string;
  slug: string;
  name: string;
  description: string;
  versions: { id: string; version: string; commit_sha: string; services: number }[];
};

export const useTemplates = () =>
  useQuery({ queryKey: ["templates"], queryFn: () => get<Template[]>("/templates") });

export function Templates({ me }: { me: Me }) {
  const templates = useTemplates();
  const [publishing, setPublishing] = useState("");
  return (
    <>
      <Title>Templates</Title>
      <Loaded query={templates}>
        {(items) => (
          <div className="space-y-10">
            {items.map((template) => (
              <section key={template.id} aria-label={template.name}>
                <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <h2>{template.name}</h2>
                    <p className="text-muted">{template.description}</p>
                  </div>
                  {can(me, "template.manage") && publishing !== template.id && (
                    <button className="button" aria-label={`Publish a version of ${template.name}`} onClick={() => setPublishing(template.id)}>
                      Publish version
                    </button>
                  )}
                </div>
                {publishing === template.id && <PublishForm template={template} close={() => setPublishing("")} />}
                {template.versions.length ? (
                  <Table head={["Version", "Commit", "Services created"]}>
                    {template.versions.map((version) => (
                      <tr key={version.id}>
                        <td>{version.version}</td>
                        <td className="font-mono">{version.commit_sha.slice(0, 7)}</td>
                        <td>{version.services}</td>
                      </tr>
                    ))}
                  </Table>
                ) : (
                  <Empty>No version is published, so this template cannot be used yet.</Empty>
                )}
              </section>
            ))}
          </div>
        )}
      </Loaded>
    </>
  );
}

function PublishForm({ template, close }: { template: Template; close: () => void }) {
  const submit = useSubmit([["templates"]], close);
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(event.currentTarget));
    submit.mutate({ path: `/templates/${template.id}/versions`, method: "POST", body });
  };
  return (
    <form onSubmit={send} className="mb-6 max-w-lg space-y-5">
      <Field label="Version" hint="For example 1.0.0, matching the Git tag v1.0.0.">
        {(id, hint) => <input id={id} aria-describedby={hint} name="version" className="field" required maxLength={20} pattern="\d+\.\d+\.\d+" title="Three numbers, for example 1.0.0" autoComplete="off" />}
      </Field>
      <Field label="Commit" hint="The full 40-character hash the tag points to. Services always get exactly this commit.">
        {(id, hint) => <input id={id} aria-describedby={hint} name="commit_sha" className="field font-mono" required pattern="[0-9a-f]{40}" title="40 lowercase hexadecimal characters" autoComplete="off" spellCheck={false} />}
      </Field>
      <Problem error={submit.error} />
      <div className="flex gap-3">
        <button className="button primary" disabled={submit.isPending}>Publish</button>
        <button type="button" className="button" onClick={close}>Cancel</button>
      </div>
    </form>
  );
}
