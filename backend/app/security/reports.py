"""Reads what the policies in the cluster said about the services that run there."""

from pydantic import BaseModel

from app.environments.cluster import Cluster

PATH = "/apis/wgpolicyk8s.io/v1alpha2/policyreports"


class Violation(BaseModel):
    policy: str
    about: str
    message: str


def violations(cluster=Cluster) -> dict[str, list[Violation]]:
    """Broken policies by namespace. Raises Unreachable, because no answer is no approval."""
    found: dict[str, list[Violation]] = {}
    with cluster() as api:
        reply, more = {}, None
        while more != "":
            reply = api.get(PATH, limit=250, **({"continue": more} if more else {}))
            if reply is None:
                raise NotInstalled
            for report in reply["items"]:
                scope = report.get("scope") or {}
                about = f"{scope.get('kind', '')} {scope.get('name', '')}".strip()
                for result in report.get("results") or []:
                    if result.get("result") in ("fail", "error"):
                        found.setdefault(report["metadata"]["namespace"], []).append(Violation(
                            policy=result["policy"], about=about,
                            message=(result.get("message") or "")[:500]))  # fmt: skip
            more = (reply.get("metadata") or {}).get("continue") or ""
    return found


class NotInstalled(Exception):
    """The cluster checks no policies."""
