"""Prove that every admission policy accepts what the platform deploys and refuses one bad change.

Usage: python scripts/check_policies.py [--offline]

The accepted pod and route come from the real chart, so a policy and the chart cannot drift apart.
--offline skips the two policies that ask the registry for signatures.
"""

import copy
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
POLICIES = ROOT / "infrastructure/platform/policies"
HELM = "alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba"
CLI = "ghcr.io/kyverno/kyverno-cli:v1.20.0"
REGISTRY = "ghcr.io/hassanahsan843-pixel"
# Built, scanned and signed by the platform's pipeline. Anyone may read it, so CI needs no key.
SIGNED = f"{REGISTRY}/idp-sample-api@sha256:" \
    "d8202fe1196b6d54014ce1703cff87dc31e69621d44ec795fab79215eaa8fae2"  # fmt: skip
# Correctly signed, but by somebody else's pipeline.
FOREIGN = "ghcr.io/stefanprodan/podinfo@sha256:" \
    "cab90e04829cdae73199a8402882a4e3ccaf251b8a0d50bdefede0ab3f6371e7"  # fmt: skip
NAMESPACE = "demo-dev"
# The command line tool only knows Kubernetes' own kinds.
ROUTES = {
    "apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
    "metadata": {"name": "httproutes.gateway.networking.k8s.io"},
    "spec": {
        "group": "gateway.networking.k8s.io", "scope": "Namespaced",
        "names": {"kind": "HTTPRoute", "plural": "httproutes", "singular": "httproute"},
        "versions": [{"name": "v1", "served": True, "storage": True, "schema": {"openAPIV3Schema": {
            "type": "object", "x-kubernetes-preserve-unknown-fields": True}}}],
    },
}  # fmt: skip


def run(*command, **options):
    done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False,
                          **options)  # fmt: skip
    if done.returncode:
        sys.exit(f"{done.stdout[-6000:]}{done.stderr[-3000:]}")
    return done.stdout


def rendered(workload="web"):
    """What the chart makes for one service, by kind."""
    values = ["--set", f"image={SIGNED},workload={workload},resources.requests.cpu=50m,"
              "resources.requests.memory=96Mi,resources.limits.memory=192Mi"]  # fmt: skip
    if workload == "web":
        values += ["--set", "hostname=demo.dev.idp.localhost"]
    text = run("docker", "run", "--rm", "-v", f"{ROOT / 'charts'}:/charts:ro", HELM, "template",
               "demo", "/charts/idp-service", "-n", NAMESPACE, *values)  # fmt: skip
    return {item["kind"]: item for item in yaml.safe_load_all(text) if item}


def named(item, name):
    item = copy.deepcopy(item)
    item["metadata"] = item.get("metadata", {}) | {"name": name, "namespace": NAMESPACE}
    return item


def cases():
    """Policy, resource and what the policy must say about it."""
    web, worker = rendered(), rendered("worker")
    template = web["Rollout"]["spec"]["template"]
    pod = {"apiVersion": "v1", "kind": "Pod", **copy.deepcopy(template)}
    other = {"apiVersion": "v1", "kind": "Pod",
             **copy.deepcopy(worker["Deployment"]["spec"]["template"])}  # fmt: skip

    def bad(name, change):
        item = named(pod, name)
        change(item["spec"], item["spec"]["containers"][0])
        return item

    def second(spec, container):
        """The rule must also look at the containers that run before the service."""
        spec["initContainers"] = [{"name": "first", "image": container["image"]}]

    metrics = web["AnalysisTemplate"]["spec"]["metrics"]
    job = next(m["provider"]["job"] for m in metrics if "job" in m["provider"])
    once = {"apiVersion": "v1", "kind": "Pod", **copy.deepcopy(job["spec"]["template"])}
    old = named(once, "other-check")
    old["spec"]["containers"][0]["image"] = "docker.io/curlimages/curl:latest"
    good = [named(pod, "web"), named(other, "worker"), named(once, "release-check")]
    refused = {
        "require-non-root": [
            bad("root", lambda s, c: s["securityContext"].pop("runAsNonRoot")),
            bad("uid-zero", lambda s, c: c["securityContext"].update(runAsUser=0)),
            bad("escalates", lambda s, c: c["securityContext"].pop("allowPrivilegeEscalation")),
            bad("first-escalates", second),
        ],
        "deny-privileged": [
            bad("privileged", lambda s, c: c["securityContext"].update(privileged=True)),
            bad("host-network", lambda s, c: s.update(hostNetwork=True)),
            bad("host-processes", lambda s, c: s.update(hostPID=True)),
            bad("host-folder", lambda s, c: s.update(
                volumes=[{"name": "v", "hostPath": {"path": "/"}}])),
        ],
        "require-resources": [
            bad("no-limit", lambda s, c: c["resources"].pop("limits")),
            bad("no-request", lambda s, c: c["resources"].pop("requests")),
            bad("first-without", second),
        ],
        "require-probes": [
            bad("never-ready", lambda s, c: c.pop("readinessProbe")),
            bad("never-checked", lambda s, c: c.pop("livenessProbe")),
        ],
        "allowed-registries": [
            bad("elsewhere", lambda s, c: c.update(image=SIGNED.replace("ghcr.io", "docker.io"))),
            bad("lookalike", lambda s, c: c.update(image=SIGNED.replace("pixel/", "pixels/"))),
            bad("tag", lambda s, c: c.update(image=f"{REGISTRY}/idp-demo:latest")),
            old,
        ],
    }  # fmt: skip
    found = [(p, item, "pass") for p in refused for item in good]
    found += [(p, item, "fail") for p, items in refused.items() for item in items]

    route = web["HTTPRoute"]
    found += [("restrict-public-routes", named(route, "own-address"), "pass")]
    for name, hosts in (("other-address", ["shop.example.com"]), ("every-address", None),
                        ("two-addresses", ["demo.dev.idp.localhost", "a.localhost"])):  # fmt: skip
        item = named(route, name)
        item["spec"]["hostnames"] = hosts
        if hosts is None:
            del item["spec"]["hostnames"]
        found.append(("restrict-public-routes", item, "fail"))
    service = {"apiVersion": "v1", "kind": "Service", "spec": {"ports": [{"port": 80}]}}
    found.append(("restrict-public-services", named(service, "inside"), "pass"))
    for kind in ("NodePort", "LoadBalancer"):
        item = named(service, kind.lower())
        item["spec"]["type"] = kind
        found.append(("restrict-public-services", item, "fail"))
    if "--offline" not in sys.argv:
        stranger = bad("stranger", lambda s, c: c.update(image=FOREIGN))
        for policy in ("verify-signature", "verify-scan"):
            found += [(policy, good[0], "pass"), (policy, stranger, "fail")]
    return found


def signers():
    """The pipelines the policies trust are exactly the released ones."""
    lines = run("git", "ls-remote", "--tags", "origin", "v*", cwd=ROOT).splitlines()
    tags = dict(reversed(line.split("\t")) for line in lines)
    released = {commit for ref, commit in tags.items() if f"{ref}^{{}}" not in tags}
    for policy in yaml.safe_load_all((POLICIES / "images.yaml").read_text("utf-8")):
        (name,) = policy["spec"]["attestors"][0]["cosign"]["keyless"]["identities"]
        listed = set(name["subjectRegExp"].rpartition("@(")[2].removesuffix(")$").split("|"))
        listed.discard("refs/heads/main")
        if listed != released:
            sys.exit(f"{policy['metadata']['name']} trusts {sorted(listed)}, but the released "
                     f"versions are {sorted(released)}")  # fmt: skip


def main():
    signers()
    found, offline = cases(), "--offline" in sys.argv
    files = [f.name for f in sorted(POLICIES.glob("*.yaml")) if f.stem != "kustomization"]
    known = {p["metadata"]["name"]: p["kind"] for name in files
             for p in yaml.safe_load_all((POLICIES / name).read_text("utf-8"))}  # fmt: skip
    untested = set(known) - {policy for policy, _, _ in found}
    if untested and not offline:
        sys.exit(f"No test for {sorted(untested)}")
    if offline:
        files.remove("images.yaml")
    results = [
        {"policy": policy, "kind": item["kind"], "result": result, f"is{known[policy]}": True,
         "resources": [f"{NAMESPACE}/{item['metadata']['name']}"]}
        for policy, item, result in found
    ]  # fmt: skip
    unique = {(i["kind"], i["metadata"]["name"]): i for _, i, _ in found}
    labels = {"idp/service": "demo", "idp/environment": "dev"}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        place = Path(folder)
        test = {"apiVersion": "cli.kyverno.io/v1alpha1", "kind": "Test", "metadata": {"name": "t"},
                "policies": files, "resources": ["resources.yaml"], "variables": "values.yaml",
                "clusterResources": ["cluster.yaml"],
                "results": results}  # fmt: skip
        values = {"apiVersion": "cli.kyverno.io/v1alpha1", "kind": "Value",
                  "metadata": {"name": "v"},
                  "namespaceSelector": [{"name": NAMESPACE, "labels": labels}]}  # fmt: skip
        for name in files:
            (place / name).write_text((POLICIES / name).read_text("utf-8"), "utf-8")
        (place / "resources.yaml").write_text(yaml.safe_dump_all(unique.values()), "utf-8")
        cluster = {"apiVersion": "cli.kyverno.io/v1alpha1", "kind": "ClusterResource",
                   "metadata": {"name": "c"}, "spec": {"crds": ["definition.yaml"], "resources": [
                       {"apiVersion": "v1", "kind": "Namespace",
                        "metadata": {"name": NAMESPACE, "labels": labels}}]}}  # fmt: skip
        (place / "values.yaml").write_text(json.dumps(values), "utf-8")
        (place / "definition.yaml").write_text(json.dumps(ROUTES), "utf-8")
        (place / "cluster.yaml").write_text(json.dumps(cluster), "utf-8")
        (place / "kyverno-test.yaml").write_text(json.dumps(test), "utf-8")
        place.chmod(0o755)
        output = run("docker", "run", "--rm", "-v", f"{place}:/t:ro", CLI, "test", "/t",
                     "--detailed-results", "--remove-color")  # fmt: skip
    print(output)
    # A misspelled name would otherwise count as nothing to do.
    if not re.search(rf"\b{len(results)} tests? passed and 0 tests? failed", output):
        sys.exit(f"Expected {len(results)} results")
    print(f"PASS {len(results)} cases for {len(known) - len(untested)} policies")


if __name__ == "__main__":
    main()
