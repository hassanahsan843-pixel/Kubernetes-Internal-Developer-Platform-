import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { get, type Application, type Page, type Service } from "../lib/api";
import { Field, Problem } from "./ui";

/** Form fields named "service" and "environment". */
export function ServicePicker() {
  const [application, setApplication] = useState("");
  const applications = useQuery({ queryKey: ["applications", "all"], queryFn: () => get<Page<Application>>("/applications?limit=100") });
  const services = useQuery({
    queryKey: ["application", application], enabled: !!application,
    queryFn: () => get<Application & { services: Service[] }>(`/applications/${application}`),
  });
  return (
    <>
      <Field label="Application">
        {(id) => (
          <select id={id} className="field" required value={application} onChange={(event) => setApplication(event.target.value)}>
            <option value="">Choose one</option>
            {applications.data?.items.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        )}
      </Field>
      <Problem error={applications.error ?? services.error} />
      <Field label="Service">
        {(id) => (
          <select id={id} name="service" className="field" required disabled={!services.data}>
            {services.data?.services.map((item) => <option key={item.id} value={item.id}>{item.slug}</option>)}
          </select>
        )}
      </Field>
      <Field label="Environment">
        {(id) => <select id={id} name="environment" className="field" defaultValue="production">{["dev", "staging", "production"].map((name) => <option key={name}>{name}</option>)}</select>}
      </Field>
    </>
  );
}
