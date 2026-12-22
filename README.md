# GitOps state

Argo CD applies `apps/`. `state/` records known-good, blocked and past releases.
Both are written by `scripts/release.py` on the main branch.
