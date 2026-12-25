// The whole way of a service, clicked through in a real browser as three different people.
const { chromium } = require("playwright");

const PORTAL = "http://localhost:28173";
const MINUTE = 60_000;
const mark = Math.random().toString(36).slice(2, 8);
const app = `idp-e2e-${mark}`;
const service = `idp-e2e-api-${mark}`;
const started = Date.now();

function done(step, detail = "") {
  const at = Math.round((Date.now() - started) / 1000);
  console.log(`${String(at).padStart(5)} s  ok   ${step}${detail && `: ${detail}`}`);
}

async function person(browser, name) {
  const page = await (await browser.newContext({ viewport: { width: 1200, height: 900 } })).newPage();
  page.setDefaultTimeout(30_000);
  await page.goto(`${PORTAL}/api/v1/auth/login`);
  await page.fill("#username", `${name}@idp.test`);
  await page.fill("#password", process.env.PW);
  await page.click("#kc-login");
  await page.waitForURL(`${PORTAL}/**`);
  await page.getByRole("button", { name: "Sign out" }).waitFor();
  return page;
}

/** Releases the newest build and returns when the release is over. */
async function release(owner, approver, place, environment, expected) {
  await owner.goto(`${PORTAL}${place}/${environment}`);
  await owner.getByRole("button", { name: `Deploy to ${environment}` }).click();
  await owner.waitForURL("**/deployments/*");
  const address = owner.url();
  const status = owner.getByRole("status").first();
  if (approver) {
    await status.filter({ hasText: "Waiting for approval" }).waitFor({ timeout: MINUTE });
    await approver.goto(address);
    await approver.getByRole("button", { name: "Approve" }).click();
  }
  await status.filter({ hasText: /Succeeded|Rolled back|Failed|Rejected/ }).waitFor({ timeout: 12 * MINUTE });
  const said = await status.innerText();
  if (!said.includes(expected)) throw new Error(`${environment}: ${said} instead of ${expected}`);
  return address;
}

async function main(browser) {
  const developer = await person(browser, "developer");
  const devops = await person(browser, "devops");
  const sre = await person(browser, "sre");
  done("1 people sign in");

  await developer.goto(`${PORTAL}/applications/new`);
  await developer.getByLabel("Name").fill("Browser test");
  await developer.getByLabel("Identifier").fill(app);
  await developer.getByRole("button", { name: "Register application" }).click();
  await developer.getByRole("link", { name: "Create from template" }).click();
  done("2 an application is registered", app);

  await developer.getByRole("radio", { name: /FastAPI/ }).check();
  await developer.getByRole("button", { name: "Continue" }).click();
  await developer.getByLabel("Service identifier").fill(service);
  await developer.getByRole("button", { name: "Continue" }).click();
  await developer.getByRole("button", { name: "Create service" }).click();
  await developer.waitForURL("**/creations/*");
  done("3 a template is chosen");

  const repository = developer.getByRole("link", { name: "Open repository" });
  await repository.waitFor({ timeout: 3 * MINUTE });
  done("4 it has a repository", await repository.getAttribute("href"));
  await developer.getByText("its first pipeline passed").waitFor({ timeout: 10 * MINUTE });
  done("5 the pipeline ran");

  await developer.getByRole("link", { name: "Back to application" }).click();
  const place = (await developer.locator(`a[href*="/environments/dev"]`).first().getAttribute("href")).replace(/\/dev$/, "");
  await developer.goto(`${PORTAL}/pipelines?service=${place.split("/")[2]}`);
  await developer.locator("tbody tr").first().getByRole("link").first().click();
  await developer.getByText("Passed").first().waitFor();
  done("6 its tests passed");

  await devops.goto(`${PORTAL}${place}/dev`);
  await devops.getByLabel("Version").waitFor({ timeout: 5 * MINUTE }); // only verified images are offered
  done("7 its image was built, scanned and signed");

  await release(devops, null, place, "dev", "Succeeded");
  await release(devops, null, place, "staging", "Succeeded");
  await release(devops, sre, place, "production", "Succeeded");
  done("8 it runs in dev, staging and production");

  await devops.goto(`${PORTAL}${place}/production`);
  await devops.getByText("Healthy").first().waitFor({ timeout: 2 * MINUTE });
  done("9 it is healthy");

  await devops.getByRole("button", { name: "Change settings" }).click();
  await devops.getByLabel("Business check path").fill("/orders-that-do-not-exist");
  await devops.getByLabel("Status it must return").fill("200");
  await devops.getByRole("button", { name: "Save settings" }).click();
  await devops.getByRole("button", { name: "Change settings" }).waitFor();
  done("10 the next release will fail its business check");

  const failed = await release(devops, sre, place, "production", "Rolled back");
  await devops.goto(`${PORTAL}${place}/production`);
  await devops.getByText("Healthy").first().waitFor({ timeout: 2 * MINUTE });
  done("11 the platform went back by itself", failed);

  await sre.goto(`${PORTAL}/incidents`);
  await sre.getByRole("link", { name: new RegExp(service) }).first().click();
  await sre.getByRole("link", { name: "The release shortly before it" }).click();
  if (sre.url() !== failed) throw new Error(`the incident names ${sre.url()} instead of ${failed}`);
  done("12 an incident names the release");
}

(async () => {
  const browser = await chromium.launch({ args: ["--host-resolver-rules=MAP localhost host.docker.internal"] });
  try {
    await main(browser);
    console.log("PASS");
  } catch (error) {
    let number = 0;
    for (const context of browser.contexts())
      for (const page of context.pages()) await page.screenshot({ path: `/out/failed-${number++}.png`, fullPage: true }).catch(() => {});
    console.log(`FAIL ${error.message}`.slice(0, 1500));
    process.exitCode = 1;
  }
  await browser.close();
})();
