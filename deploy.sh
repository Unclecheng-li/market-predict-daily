#!/bin/bash
set -e
cd "$(dirname "$0")"
python scripts/fetch.py
python scripts/daily.py --push
