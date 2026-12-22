#!/bin/sh
# Render both charts for every kind of service, and prove that bad settings are refused.
set -eu
cd "$(dirname "$0")/.."
helm() { MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD/charts:/charts:ro" alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba "$@"; }
digest=$(printf 'a%.0s' $(seq 64))
image="image=ghcr.io/o/idp-x@sha256:$digest"
size="--set resources.requests.cpu=50m,resources.requests.memory=96Mi,resources.limits.memory=192Mi"
service() { helm template x /charts/idp-service -n x-dev --set "$image" $size "$@"; }
out=$(mktemp -d); trap 'rm -rf "$out"' EXIT
service --set hostname=x.test > "$out/web.yaml"
service --set hostname=x.test,autoscaling.enabled=true > "$out/scaled.yaml"
service --set workload=worker > "$out/worker.yaml"
for environment in dev staging production; do
  helm template e /charts/idp-environment --set service=x,environment=$environment > "$out/$environment.yaml"
done
grep -q '^  replicas: 2' "$out/web.yaml"
refuse() { if "$@" > /dev/null 2>&1; then echo "FAIL: accepted: $*"; exit 1; fi; }
refuse grep '^  replicas:' "$out/scaled.yaml"  # the autoscaler owns it
refuse grep -E 'kind: (Rollout|HTTPRoute|AnalysisTemplate)' "$out/worker.yaml"
refuse service                                                   # web without a hostname
refuse service --set hostname=x.test --set image=ghcr.io/o/x:latest  # no digest
refuse service --set hostname=x.test --set resources.limits.memory=null
refuse service --set hostname=x.test,autoscaling.min=1
refuse helm template e /charts/idp-environment --set service=x,environment=qa
refuse helm template e /charts/idp-environment --set service=X,environment=dev
cat "$out"/*.yaml | docker run --rm -i ghcr.io/yannh/kubeconform:v0.8.0 -strict -summary \
  -kubernetes-version 1.36.0 -schema-location default -schema-location \
  'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
echo "PASS charts"
