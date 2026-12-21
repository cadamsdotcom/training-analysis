#!/bin/sh
# Run all tests.
#   ./run_tests.sh              Python + Node planner tests + headless-Chrome check of out/report.html
#   ./run_tests.sh --headless   skip the Chrome check (servers / the Pi)
# Optional end-to-end rebuild: TRI_GARMIN=<garmin>/DI_CONNECT TRI_RUNALYZE=<runalyze> ./run_tests.sh
set -e
cd "$(dirname "$0")"
python3 -I -W ignore::ResourceWarning -m unittest discover -s tests
if command -v node >/dev/null 2>&1; then
  node --test tests/planner.test.mjs
  if [ "${1:-}" != "--headless" ]; then node tests/browser_check.mjs out/report.html; fi
else
  echo "SKIP Node tests: node not installed"
fi
