#!/bin/bash
# The door to our models: only with the password, and only for chat requests. Runs on each GPU pod.
#
#   bash gate.sh
#
# Runpod makes port 8888 reachable as https://<pod>-8888.proxy.runpod.net. Usually Jupyter sits there. We don't use it.
# The password is made once and lies in /workspace, which both pods share. It is never printed.
secret=/workspace/gate-password
[ -s $secret ] || (umask 077; openssl rand -hex 32 > $secret)
password=$(cat $secret)
[ ${#password} = 64 ] || { echo "The password has the wrong length."; exit 1; }

umask 077
cat > /root/gate.conf <<END
pid /root/gate.pid;
worker_processes 2;
events { worker_connections 2048; }
http {
  access_log off;
  error_log /root/log/gate.txt;
  map_hash_bucket_size 256;  # the password is long
  client_max_body_size 40m;  # up to 4 receipts as pictures
  map \$http_authorization \$allowed { default 0; "Bearer $password" 1; }
  server {
    listen 8888;
    location = /health { return 200 "open\n"; }
    location = /v1/chat/completions {
      if (\$allowed = 0) { return 401; }
      proxy_pass http://127.0.0.1:8000;
      proxy_http_version 1.1;
      proxy_set_header Connection "";
      proxy_set_header Authorization "";
      proxy_buffering off;
      proxy_read_timeout 120s;
    }
    location / { return 404; }
  }
}
END
[ -f /root/gate.pid ] && kill "$(cat /root/gate.pid)" 2> /dev/null
pkill -f "[j]upyter-lab"; sleep 3
nginx -c /root/gate.conf < /dev/null > /root/log/gate_start.txt 2>&1 && echo "The door is open on port 8888, with the password."
