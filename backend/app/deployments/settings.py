"""What a team may set for a service in one environment, and the chart values it becomes."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.config import get_settings

Strategy = Literal["canary", "bluegreen", "rolling", "recreate"]
GATED = ("canary", "bluegreen")  # judged by Argo Rollouts while they happen
CPU_REQUEST_M = 50
SECRET_NAME = re.compile(r"(PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|PRIVATE|API_?KEY|_KEY$|_DSN$)")
SECRET_VALUE = re.compile(r"-----BEGIN|://[^/\s:]*:[^/\s@]+@|\bgh[a-z]_\w{20}|\bAKIA[A-Z0-9]{12}")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Autoscaling(Strict):
    enabled: bool = False
    min: int = Field(2, ge=2, le=10)
    max: int = Field(4, ge=2, le=10)
    cpu_percent: int = Field(70, ge=20, le=90)

    @model_validator(mode="after")
    def ordered(self):
        if self.max < self.min:
            raise ValueError("The largest number of pods is below the smallest.")
        return self


class Check(Strict):
    path: str = Field("/", pattern=r"^/[A-Za-z0-9._~/-]*$", max_length=200)
    expect: int | None = Field(None, ge=100, le=599)


class ServiceSettings(Strict):
    strategy: Strategy = "canary"
    replicas: int = Field(1, ge=1, le=10)
    autoscaling: Autoscaling = Autoscaling()
    cpu_request_m: int = Field(CPU_REQUEST_M, ge=10, le=1000)
    memory_mb: int = Field(192, ge=64, le=1024)
    canary_steps: list[Annotated[int, Field(ge=1, le=99)]] = Field([50], min_length=1, max_length=5)
    max_error_percent: float = Field(1, gt=0, le=50)
    max_p95_ms: int = Field(500, ge=10, le=10_000)
    ready_seconds: int = Field(120, ge=30, le=600)
    check: Check = Check()
    env: dict[str, str] = Field({}, max_length=50)

    @field_validator("canary_steps")
    @classmethod
    def rising(cls, steps):
        if sorted(set(steps)) != steps:
            raise ValueError("Each step must send more traffic than the one before.")
        return steps

    @field_validator("env")
    @classmethod
    def plain(cls, env):
        for name, value in env.items():
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name) or len(value) > 1000:
                raise ValueError("Names use A-Z, 0-9 and _. Values hold up to 1000 characters.")
            # These values are committed to Git, where anyone may read them.
            if SECRET_NAME.search(name) or SECRET_VALUE.search(value):
                raise ValueError(f"{name} looks like a secret. Settings here are not private.")
        return env

    @property
    def most_pods(self) -> int:
        """While a release is in progress, when two versions run side by side."""
        steady = self.autoscaling.max if self.autoscaling.enabled else self.replicas
        extra = {"rolling": 1, "recreate": 0}.get(self.strategy, steady)
        return steady + extra


# Later values win: these defaults, then what the team set. The merged result is stored
# with every deployment, so a rollback restores exactly what ran before.
ENVIRONMENT_DEFAULTS = {
    "dev": {"replicas": 1, "canary_steps": [50]},
    "staging": {"replicas": 2, "canary_steps": [25, 50]},
    "production": {"canary_steps": [5, 25, 50],
                   "autoscaling": {"enabled": True, "min": 2, "max": 10}},
}  # fmt: skip
# The same numbers as charts/idp-environment/values.yaml: pods, CPU, memory request and limit.
QUOTAS = {"dev": (10, 1000, 1024, 2048), "staging": (10, 1000, 1024, 2048),
          "production": (22, 2000, 2560, 4608)}  # fmt: skip


def merged(environment: str, runtime_is_worker: bool, overrides: dict) -> ServiceSettings:
    base = dict(ENVIRONMENT_DEFAULTS[environment])
    if runtime_is_worker:
        base["strategy"] = "rolling"
    if "autoscaling" in overrides and "autoscaling" in base:
        overrides = overrides | {"autoscaling": base["autoscaling"] | overrides["autoscaling"]}
    return ServiceSettings.model_validate(base | overrides)


def problem(settings: ServiceSettings, environment: str, *, worker: bool, tier: int) -> str | None:
    """Why this combination cannot run, if it cannot."""
    if worker and settings.strategy in GATED:
        return "A worker has no traffic to shift. Choose rolling or recreate."
    if settings.strategy == "recreate" and tier == 1:
        return "Recreate causes downtime, which is not allowed for a tier 1 service."
    pods, cpu, request, limit = QUOTAS[environment]
    count = settings.most_pods
    check = 1 if settings.strategy in GATED else 0  # the pod that sends test requests
    needs = (
        ("pods", count + check, pods),
        ("CPU (millicores)", count * settings.cpu_request_m + check * 20, cpu),
        ("reserved memory (MB)", count * (settings.memory_mb // 2) + check * 32, request),
        ("memory (MB)", count * settings.memory_mb + check * 64, limit),
    )
    for name, needed, allowed in needs:
        if needed > allowed:
            return (f"This needs up to {needed} {name} during a release, "
                    f"and {environment} allows {allowed}.")  # fmt: skip
    return None


def hostname(service: str, environment: str) -> str:
    return f"{service}.{environment}.{get_settings().services_domain}"


def chart_values(settings: ServiceSettings, *, service: str, environment: str, worker: bool,
                 image: str, commit: str, release: str,
                 secrets: dict[str, int], previous_secrets: dict[str, int]) -> dict:  # fmt: skip
    scale = settings.autoscaling
    pull = get_settings().pull_secret_name
    return ({"pullSecret": pull} if pull else {}) | {
        "image": image, "version": commit, "release": release,
        "workload": "worker" if worker else "web",
        "strategy": settings.strategy, "replicas": settings.replicas,
        "autoscaling": {"enabled": scale.enabled, "min": scale.min, "max": scale.max,
                        "cpuPercent": scale.cpu_percent},
        "hostname": "" if worker else hostname(service, environment),
        "resources": {
            "requests": {"cpu": f"{settings.cpu_request_m}m",
                         "memory": f"{settings.memory_mb // 2}Mi"},
            "limits": {"memory": f"{settings.memory_mb}Mi"},
        },
        # Names and versions only. The old set stays until the old pods are gone.
        "secrets": secrets,
        "previousSecrets": previous_secrets if previous_secrets != secrets else {},
        "env": settings.env, "deadlineSeconds": settings.ready_seconds,
        "canary": {"steps": settings.canary_steps},
        "check": {"path": settings.check.path, "expect": str(settings.check.expect or "")},
        "gate": {"maxErrorRate": settings.max_error_percent / 100,
                 "maxP95Seconds": settings.max_p95_ms / 1000},
    }  # fmt: skip
