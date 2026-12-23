#!/usr/bin/env bash
# Runs the tests, keeps the full log and prints a short summary.
mkdir -p build
python3 run_tests.py 2>&1 | tee build/test.log | grep -E '^(Ran|OK)'
echo "checks finished"
