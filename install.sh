#!/usr/bin/env bash
# Run from the Unraid web console. An existing share is preserved.
set -euo pipefail
umask 077
app=/mnt/user/appdata/localface
library=/mnt/user/models
image=python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e
port=${PORT:-8090}
ip=${NAS_IP:-$(ip -4 route get 1.1.1.1 | awk '{for(i=1;i<NF;i++) if($i=="src") print $(i+1)}')}
[[ "$port" =~ ^[1-9][0-9]{0,4}$ && "$port" -lt 65536 ]] || { echo "Invalid port"; exit 1; }
[[ "$ip" =~ ^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)[0-9.]+$ ]] || { echo "Set NAS_IP to your private LAN IPv4 address."; exit 1; }
[[ -d /mnt/user && -d /mnt/user/appdata ]] || { echo "Start your Unraid array and enable Docker first."; exit 1; }
docker info >/dev/null
if docker container inspect localface >/dev/null 2>&1; then
  echo "LocalFace already exists. See README for updates."; exit 1
fi
if [[ ! -d "$library" ]]; then
  mkdir "$library"
  chown 99:100 "$library"
  chmod 2775 "$library"
fi
mkdir -p "$app"
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
curl -fsSL --retry 3 https://codeload.github.com/Untitled1-Agent/LocalFace/tar.gz/refs/heads/main -o "$stage/src.tgz"
tar xzf "$stage/src.tgz" -C "$stage" --strip-components=1
docker pull "$image"
mkdir -p "$app/web"
chmod 755 "$app/web"
install -m 644 "$stage/server.py" "$stage/index.html" "$app/web/"
if [[ ! -s "$app/admin.env" ]]; then
  key=$(openssl rand -hex 20)
  printf 'ADMIN_KEY=%s\n' "$key" > "$app/admin.env"
fi
chmod 600 "$app/admin.env"
docker run -d --name localface --user 99:100 --restart unless-stopped \
  --label 'net.unraid.docker.webui=http://[IP]:[PORT:8090]/' \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  --log-opt max-size=5m --log-opt max-file=2 \
  -p "$ip:$port:8090" --env-file "$app/admin.env" \
  -v "$app/web:/app:ro" -v "$library:/models:rw" "$image" python -B /app/server.py
for attempt in {1..30}; do
  if curl -fsS --max-time 3 "http://$ip:$port/api/status" >/dev/null 2>&1; then
    echo "LocalFace is ready at http://$ip:$port/"
    echo "Keep this key private. Find it again in $app/admin.env"
    cat "$app/admin.env"
    echo "Enable private SMB access under Shares > models for Finder and Windows."
    exit 0
  fi
  sleep 1
done
echo 'Startup check failed. Check docker logs localface.'
exit 1
