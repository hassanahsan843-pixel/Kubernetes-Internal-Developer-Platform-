#!/bin/sh
# Check and test every Terraform module without a cluster. Needs the network for providers.
set -eu
cd "$(dirname "$0")/.."
image="hashicorp/terraform:1.17.3@sha256:6d6999dfef9c3b8c2e2b34bd13cd8c5f856b17565933d505c62add4893891a0f"
MSYS_NO_PATHCONV=1 docker run --rm --dns 1.1.1.1 -v "$(pwd -W 2> /dev/null || pwd)/infrastructure:/src:ro" \
  -v idp-terraform-test:/cache --entrypoint sh "$image" -euc '
  cp -r /src /work && cd /work/terraform
  terraform fmt -check -recursive -diff
  mkdir -p /cache/plugins && export TF_PLUGIN_CACHE_DIR=/cache/plugins TF_PLUGIN_CACHE_MAY_BREAK_DEPENDENCY_LOCK_FILE=1
  # One after the other, because they share the folder of downloaded providers.
  for folder in modules/*/ live/*/; do
    terraform -chdir="$folder" init -backend=false -input=false > /tmp/log 2>&1 || { cat /tmp/log; exit 1; }
  done
  printf "%s\n" modules/*/ live/*/ | xargs -P 3 -I {} sh -euc "
    log=/tmp/\$(echo {} | tr / -)
    { terraform -chdir={} validate -no-color &&
      if [ -d {}tests ]; then terraform -chdir={} test -no-color; fi
    } > \$log 2>&1 && code=0 || code=1
    echo \"== {}\"; cat \$log; exit \$code"
'
echo "PASS terraform"
