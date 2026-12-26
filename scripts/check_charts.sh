#!/bin/sh
# Render the charts for every kind of service and the platform itself, and prove that bad settings are refused.
set -eu
cd "$(dirname "$0")/.."
# One container for all of them: starting one per case takes minutes.
render() {
  docker run --rm -i -v "$(pwd -W 2> /dev/null || pwd)/charts:/charts:ro" --entrypoint sh \
    alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba -eu -s << 'INSIDE'
image="image=ghcr.io/o/idp-x@sha256:$(printf 'a%.0s' $(seq 64))"
size="resources.requests.cpu=50m,resources.requests.memory=96Mi,resources.limits.memory=192Mi"
service() { helm template x /charts/idp-service -n x-dev --set "$image" --set "$size" "$@"; }
environment() { helm template e /charts/idp-environment --set "$1"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
refuse() { if "$@" > /dev/null 2>&1; then fail "accepted: $*"; fi; }

service --set hostname=x.test > /tmp/web.yaml
service --set hostname=x.test,autoscaling.enabled=true > /tmp/scaled.yaml
service --set workload=worker > /tmp/worker.yaml
for strategy in canary bluegreen rolling recreate; do
  service --set hostname=x.test,strategy=$strategy,release=r1,env.MODE=fast > /tmp/$strategy.yaml
done
service --set hostname=x.test,secrets.API_KEY=3,previousSecrets.API_KEY=2 > /tmp/secrets.yaml
for name in dev staging production; do environment service=x,environment=$name > /tmp/$name.yaml; done

grep -q '^  replicas: 2' /tmp/web.yaml || fail "replicas are missing"
refuse grep '^  replicas:' /tmp/scaled.yaml  # the autoscaler owns it
refuse grep -E 'kind: (Rollout|HTTPRoute|AnalysisTemplate)' /tmp/worker.yaml
refuse grep -E 'kind: (Rollout|AnalysisTemplate)' /tmp/rolling.yaml /tmp/recreate.yaml
# An empty answer must stay an error that is asked again. These would let it pass or end the check.
refuse grep -E 'inconclusiveLimit|len\(result\)' /tmp/canary.yaml /tmp/bluegreen.yaml
[ "$(grep -c 'consecutiveErrorLimit: 1000' /tmp/canary.yaml)" = 4 ] || fail "a gate gives up without data"
refuse service                                                       # web without a hostname
refuse service --set hostname=x.test --set image=ghcr.io/o/x:latest  # no digest
refuse service --set hostname=x.test --set resources.limits.memory=null
refuse service --set hostname=x.test,autoscaling.min=1
refuse service --set hostname=x.test,strategy=other
refuse service --set hostname=x.test,check.path=http://elsewhere
refuse service --set workload=worker,strategy=canary
[ "$(grep -c 'kind: ExternalSecret' /tmp/secrets.yaml)" = 2 ] || fail "the old secret is gone too early"
refuse grep -E "ExternalSecret|imagePullSecrets" /tmp/web.yaml
service --set hostname=x.test,pullSecret=registry | grep -q "imagePullSecrets: \[{name: registry}\]" || fail "no key for images"
refuse service --set hostname=x.test,secrets.api-key=1
refuse service --set hostname=x.test --set-string secrets.API_KEY=value  # a version, never a value
refuse environment service=x,environment=qa
refuse environment service=X,environment=dev

digest="sha256:$(printf 'a%.0s' $(seq 64))"
platform() { helm template idp /charts/idp-platform -n idp-platform --set hostname=p.test --set "$@"; }
both="images.backend=ghcr.io/o/b@$digest,images.portal=ghcr.io/o/p@$digest"
platform "$both" --set settings.IDP_GITHUB_OWNER=o > /tmp/platform.yaml
[ "$(grep -c 'key: IDP_MIGRATION_URL' /tmp/platform.yaml)" = 1 ] || fail "only the migration may own the schema"
refuse platform "images.backend=ghcr.io/o/b:latest,images.portal=ghcr.io/o/p@$digest"
refuse platform "$both" --set settings.IDP_COOKIE_KEY=x  # secrets do not belong in values
platform "$both" --set api.autoscaling.enabled=true,worker.replicas=2 > /tmp/platform-scaled.yaml
[ "$(grep -c '^  replicas: 2' /tmp/platform-scaled.yaml)" = 2 ] || fail "the autoscaler does not own the API"
refuse platform "$both" --set api.replicas=10  # more connections than the database has
platform "$both" --set api.replicas=10,database.maxConnections=250 > /tmp/platform-many.yaml
login() { helm template login /charts/idp-keycloak -n idp-platform --set database.url=jdbc:postgresql://db:5432/keycloak "$@"; }
login --set hostname=login.example.com,publicUrl=https://idp.example.com > /tmp/login.yaml
refuse grep -E 'idp\.test|start-dev|localhost:' /tmp/login.yaml  # nothing made for one computer
refuse login --set hostname=login.example.com,publicUrl=http://idp.example.com
for file in /tmp/*.yaml; do echo "---"; cat "$file"; done
INSIDE
}
rendered=$(render)  # stops here if a check fails
validate() {
  printf '%s\n' "$rendered" | docker run --rm -i --user 0 -v idp-schemas://cache ghcr.io/yannh/kubeconform:v0.8.0 -strict -summary -cache //cache \
    -kubernetes-version 1.36.0 -schema-location default -schema-location \
    'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' 2>&1
}
# A schema that could not be downloaded says nothing about a chart. What arrived is kept, so each
# try needs fewer. A wrong chart fails at once.
for try in 1 2 3 4 5; do
  if said=$(validate); then
    printf '%s\n' "$said" | tail -n 1
    echo "PASS charts"
    exit 0
  fi
  case "$said" in *"Invalid: 0,"*) sleep $((try * 10)) ;; *) break ;; esac
done
printf '%s\n' "$said"
echo "FAIL charts"
exit 1
