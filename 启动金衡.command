#!/bin/bash
set -e
cd "$(dirname "$0")"
exec ./manage.sh app start
