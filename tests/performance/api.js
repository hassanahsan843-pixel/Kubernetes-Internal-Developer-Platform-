// 50 people with open portals. Each asks what the pages ask, one page after another.
import http from "k6/http";
import { check, sleep } from "k6";

const API = "http://host.docker.internal:28173/api/v1";
const PAGES = JSON.parse(__ENV.PAGES);

export const options = {
  scenarios: { people: { executor: "constant-vus", vus: 50, duration: __ENV.LASTS || "60s" } },
  thresholds: { http_req_duration: ["p(95)<300"], http_req_failed: ["rate<0.001"], checks: ["rate==1"] },
  summaryTrendStats: ["med", "p(90)", "p(95)", "p(99)", "max"],
};

export default function () {
  const page = PAGES[Math.floor(Math.random() * PAGES.length)];
  const all = page.map((path) => ({
    method: "GET", url: API + path,
    params: { headers: { Cookie: __ENV.COOKIE, Host: "localhost:28173" }, tags: { name: path } },
  }));
  for (const reply of http.batch(all)) check(reply, { answered: (r) => r.status === 200 });
  sleep(0.5 + Math.random());
}

export function handleSummary(data) {
  return { stdout: JSON.stringify(data.metrics) };
}
