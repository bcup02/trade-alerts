#!/usr/bin/env bash
# Warn-only checks for a NEW host before the observation watcher's first run (sourced by install.sh; tested on its own).
#
#   watch_preflight <home-dir>
#
# Prints a WARNING line for each thing the watcher needs that is missing; never fails, never prints a secret:
#   - the five clones it reads (registry clone + four strategy clones under <home-dir>); the unit skips missing ones,
#     so the registry checks would report errors instead of results.
# Returns the number of warnings in WATCH_PREFLIGHT_WARNINGS.

watch_preflight() {
  local home=$1 repo
  WATCH_PREFLIGHT_WARNINGS=0
  for repo in trade-alerts ed-seykota-systematic-trend-following mexc-4h-momentum-trailing-stop my-crypto-bot btc-bull-market-competition; do
    if [[ ! -d $home/$repo/.git ]]; then
      echo "WARNING: no clone $home/$repo (the watcher's registry/strategy checks will report errors until it exists)." >&2
      WATCH_PREFLIGHT_WARNINGS=$((WATCH_PREFLIGHT_WARNINGS + 1))
    fi
  done
  echo "Preflight: $WATCH_PREFLIGHT_WARNINGS warning(s)."
  return 0
}
