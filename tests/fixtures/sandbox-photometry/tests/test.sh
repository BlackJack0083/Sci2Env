#!/bin/bash
set -eu
mkdir -p /logs/verifier
score=0
if grep -qx 11 /app/median.txt; then score=1; fi
echo "$score" > /logs/verifier/reward.txt
