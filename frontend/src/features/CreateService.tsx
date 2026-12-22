import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Field, Loaded, Problem, SLUG, Title } from "../components/ui";
import { get, type Application, type Me } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";
import { useTemplates } from "./Templates";

type Creation = {
  id: string;
  application_id: string;
  service_slug: string;
  template: string;
  template_version: string;
  status: "running" | "failed" | "succeeded";
  step: string;
  error: string | null;
  repository_url: string | null;
};

export function CreateService() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const templates = useTemplates();
  const github = useQuery({ queryKey: ["availability"], queryFn: () => get<{ available: boolean }>("/creations/availability") });
  const submit = useSubmit<Creation>([["application", id]], (made) => void navigate(`/creations/${made.id}`));
  // Kept here, so going back from the review never loses what was typed.
  const [draft, setDraft] = useState({ template: "", slug: "", description: "", tier: "3" });
  const [step, setStep] = useState(0);
  const set = (name: keyof typeof draft) => (event: { target: { value: string } }) =>
    setDraft((old) => ({ ...old, [name]: event.target.value }));
  const next = (event: FormEvent) => {
    event.preventDefault();
    setStep(step + 1);
  };
  return (
    <>
      <Title>Create a service</Title>
      <Loaded query={templates}>
        {(all) => {
          if (github.data && !github.data.available) {
            return (
              <p className="max-w-prose">
                The platform is not connected to GitHub yet, so it cannot create repositories. A
                platform administrator needs to set up the GitHub App first.
              </p>
            );
          }
          const usable = all.filter((template) => template.versions.length);
          if (!usable.length) return <p>No template has a published version yet. Ask a platform engineer to publish one.</p>;
          const chosen = usable.find((template) => template.id === draft.template);
          const version = chosen?.versions[0];
          const back = <button type="button" className="button" onClick={() => setStep(step - 1)}>Back</button>;
          return (
            <div className="max-w-lg">
              <p className="text-muted mb-5">Step {step + 1} of 3</p>
              {step === 0 && (
                <form onSubmit={next} className="space-y-5">
                  <fieldset>
                    <legend className="mb-2 font-semibold">Choose a template</legend>
                    {usable.map((template) => (
                      <label key={template.id} className="border-line flex gap-3 border-t py-3">
                        <input type="radio" name="template" value={template.id} required checked={draft.template === template.id} onChange={set("template")} className="mt-1 size-4" />
                        <span>
                          <span className="font-medium">{template.name}</span>
                          <span className="text-muted block">{template.description}</span>
                        </span>
                      </label>
                    ))}
                  </fieldset>
                  <button className="button primary">Continue</button>
                </form>
              )}
              {step === 1 && (
                <form onSubmit={next} className="space-y-5">
                  <Field label="Service identifier" hint="Also the repository name, for example payments-api. It cannot be changed later.">
                    {(field, hint) => <input id={field} aria-describedby={hint} className="field font-mono" {...SLUG} value={draft.slug} onChange={set("slug")} />}
                  </Field>
                  <Field label="Description (optional)">
                    {(field) => <input id={field} className="field" maxLength={300} value={draft.description} onChange={set("description")} />}
                  </Field>
                  <Field label="Tier" hint="Tier 1 is the most critical.">
                    {(field, hint) => (
                      <select id={field} aria-describedby={hint} className="field" value={draft.tier} onChange={set("tier")}>
                        {[1, 2, 3].map((tier) => <option key={tier}>{tier}</option>)}
                      </select>
                    )}
                  </Field>
                  <div className="flex gap-3"><button className="button primary">Continue</button>{back}</div>
                </form>
              )}
              {step === 2 && chosen && version && (
                <div className="space-y-5">
                  <h2>Review</h2>
                  <dl className="grid grid-cols-[8rem_1fr] gap-y-2 [&_dt]:text-muted">
                    <dt>Template</dt><dd>{chosen.name} {version.version}</dd>
                    <dt>Identifier</dt><dd className="font-mono break-all">{draft.slug}</dd>
                    <dt>Description</dt><dd>{draft.description || "None"}</dd>
                    <dt>Tier</dt><dd>{draft.tier}</dd>
                  </dl>
                  <p>This creates a <strong>public</strong> GitHub repository and runs its first pipeline.</p>
                  <Problem error={submit.error} />
                  <div className="flex gap-3">
                    <button
                      className="button primary"
                      disabled={submit.isPending}
                      onClick={() =>
                        submit.mutate({
                          path: `/applications/${id}/creations`,
                          method: "POST",
                          body: { slug: draft.slug, description: draft.description, tier: Number(draft.tier), template_version_id: version.id },
                        })
                      }
                    >
                      {submit.isPending ? "Starting…" : "Create service"}
                    </button>
                    {back}
                  </div>
                </div>
              )}
            </div>
          );
        }}
      </Loaded>
    </>
  );
}

const STEPS = [
  ["generate", "Generate the code"],
  ["repository", "Create the repository"],
  ["push", "Push the first commit"],
  ["protect", "Protect the main branch"],
  ["build", "Run the first pipeline"],
] as const;

export function CreationProgress({ me }: { me: Me }) {
  const { id = "" } = useParams();
  const query = useQuery({
    queryKey: ["creation", id],
    queryFn: () => get<Creation>(`/creations/${encodeURIComponent(id)}`),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2_000 : 30_000),
  });
  const owner = useQuery({
    queryKey: ["application-owner", query.data?.application_id],
    queryFn: () => get<Application>(`/applications/${query.data!.application_id}`),
    enabled: !!query.data,
  });
  const retry = useSubmit([["creation", id]]);
  return (
    <Loaded query={query}>
      {(made) => {
        const current = made.status === "succeeded" ? STEPS.length : STEPS.findIndex(([name]) => name === made.step);
        const mayRetry = made.status === "failed" && can(me, "catalog.write", owner.data?.owner_team_id ?? "unknown");
        return (
          <>
            <Title>{made.service_slug}</Title>
            <p className="text-muted mb-5">Created from {made.template} {made.template_version}</p>
            <ol className="border-line divide-line mb-6 max-w-lg divide-y border-y">
              {STEPS.map(([name, label], index) => {
                const failed = index === current && made.status === "failed";
                const [text, color] =
                  index < current ? ["Done", "text-good"]
                  : failed ? ["Failed", "text-bad"]
                  : index === current ? ["In progress", "text-warn"]
                  : ["Waiting", "text-muted"];
                return (
                  <li key={name} className="flex justify-between gap-4 py-2.5">
                    {label}<span className={`${color} font-medium`}>{text}</span>
                  </li>
                );
              })}
            </ol>
            <div aria-live="polite" className="space-y-4">
              {made.status === "succeeded" && <p>The service is ready and its first pipeline passed.</p>}
              {made.error && <p className="border-bad text-bad border-l-4 py-1 pl-3">{made.error}</p>}
              <Problem error={retry.error} />
              {mayRetry && (
                <div>
                  <p className="mb-3">Trying again continues from the failed step. Nothing is created twice.</p>
                  <button className="button primary" disabled={retry.isPending} onClick={() => retry.mutate({ path: `/creations/${id}/retry`, method: "POST" })}>Try again</button>
                </div>
              )}
              <p className="flex flex-wrap gap-5">
                {made.repository_url && <a href={made.repository_url} className="link">Open repository</a>}
                <Link to={`/applications/${made.application_id}`} className="link">Back to application</Link>
              </p>
            </div>
          </>
        );
      }}
    </Loaded>
  );
}
