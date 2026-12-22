# G1 results: platform foundation

Run on 2026-12-22 on one laptop, with the cluster and other work running beside it.

Start it with `task control-up`, then open <http://localhost:28173>. There is one test user per role: `developer`, `platform`, `devops`, `sre`, `security` and `admin`. They share the password `IDP_TEST_USER_PASSWORD` in `.env`, which is generated locally and never committed.

## Exit gate

| Requirement | Result | Evidence |
|---|---|---|
| Full permission matrix passes | Met | 78 role and permission pairs compared with section 7.3 of the plan, plus every protected endpoint called as every role. A test fails if a route declares no permission. |
| Audit tamper test passes | Met | The runtime role and the schema owner are both refused. A superuser's edit is found at the exact entry. |
| Killing the worker mid-job loses nothing | Met | The worker is killed while it holds a job. A second worker finishes it, and the effect is recorded once. |
| API p95 under 300 ms | Met | Slowest endpoint 162 ms. 2,403 requests from 8 clients in 20 s, through the portal's proxy, none failed. |

123 backend tests run against a real PostgreSQL, and 9 portal tests run during its image build. `tests/e2e/control_plane.py` signs in through the real Keycloak as all six users. The pages were also used by hand in a browser, in light, dark and phone sizes.

## Problems found and fixed

- **The worker failed every job, although the API worked.** It loaded only some database models, so foreign keys did not resolve. The crash test and the end-to-end check both caught it. All models are now loaded from one place.
- **A release was rolled back and blocked for lack of data.** It was released without traffic. A timeout still rolls back but no longer blocks the image, and a block can be overridden with a recorded reason.

## Known limits

- **Redis is not used yet.** Nothing in G1 needs a cache or live updates. The API has no rate limit of its own; Keycloak limits password attempts.
- **The audit chain cannot show that its newest entries were cut off.** The verification response includes the last hash and the entry count so that a copy kept elsewhere can. Storing that copy belongs to G12.
- Keycloak runs in development mode over HTTP on this machine only.
- Accessibility was designed for (labels, focus, keyboard, contrast) but not yet audited with a tool or a screen reader.
- Latency was measured with 238 applications. It has not been tested with a large catalog.
- On Windows, `localhost` tries IPv6 first and adds about 2 s to a new connection in some tools. The measurement connects over IPv4.
