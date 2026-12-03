#!/bin/bash
set -eu
printf '%s\n' 9 11 16 | sort -n | sed -n '2p' > /app/median.txt
