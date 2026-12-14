#!/bin/bash
exec 3<>/dev/tcp/127.0.0.1/3310 || exit 1
printf 'zPING\0' >&3
read -r -t 5 -d '' reply <&3 || true
[ "$reply" = "PONG" ]

