#!/bin/sh
set -eu

swanctl --stats >/dev/null
curl -fsS --max-time 3 http://127.0.0.1:1515/login/ >/dev/null
