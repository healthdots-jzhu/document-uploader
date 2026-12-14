#!/bin/sh
set -eu
# Refresh baked-in signatures (non-fatal), then keep them current; freshclam tells clamd to reload.
freshclam --stdout --foreground || echo "WARN: startup signature refresh failed; using baked-in database"
freshclam --stdout --daemon
exec clamd --foreground=true

