#!/usr/bin/env bash
# Run from the Unraid web console. An existing share is preserved.
set -euo pipefail
umask 077
app=/mnt/user/appdata/localface
library=/mnt/user/models
# DockerMan parses repository:tag, not combined tag@digest references.
image=python:3.13.18-alpine3.25
templates=/boot/config/plugins/dockerMan/templates-user
template=$templates/my-localface.xml
icon=https://raw.githubusercontent.com/Untitled1-Agent/LocalFace/main/icon.png
webui='http://[IP]:[PORT:8090]/'
port=${PORT:-8090}
ip=${NAS_IP:-$(ip -4 route get 1.1.1.1 | awk '{for(i=1;i<NF;i++) if($i=="src") print $(i+1)}')}
[[ "$port" =~ ^[1-9][0-9]{0,4}$ && "$port" -lt 65536 ]] || { echo "Invalid port"; exit 1; }
[[ "$ip" =~ ^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)[0-9.]+$ ]] || { echo "Set NAS_IP to your private LAN IPv4 address."; exit 1; }
[[ -d /mnt/user && -d /mnt/user/appdata && -d /boot/config/plugins ]] || { echo "Start your Unraid array and enable Docker first."; exit 1; }
docker info >/dev/null
if docker container inspect localface >/dev/null 2>&1; then
  echo "LocalFace already exists. See README for updates."; exit 1
fi
if [[ -e "$template" ]]; then
  echo "Keeping the existing template. Restore from Docker > Add Container > localface. See README for updates."
  exit 1
fi
mkdir -p "$templates"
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
# A numeric-only DockerMan Port field cannot preserve the host address.
# Share these arguments between the running container and future GUI edits.
extra=(--user 99:100 --restart unless-stopped --read-only --cap-drop ALL
       --security-opt no-new-privileges --log-opt max-size=5m --log-opt max-file=2
       --publish "$ip:$port:8090/tcp" --env-file "$app/admin.env")
command=(python -B /app/server.py)
cat > "$stage/my-localface.xml" <<XML
<?xml version="1.0" encoding="utf-8"?>
<Container version="2">
  <Name>localface</Name>
  <Repository>$image</Repository>
  <Registry>https://hub.docker.com/_/python</Registry>
  <Network>bridge</Network>
  <Shell>sh</Shell>
  <Privileged>false</Privileged>
  <Support>https://github.com/Untitled1-Agent/LocalFace/issues</Support>
  <Project>https://github.com/Untitled1-Agent/LocalFace</Project>
  <Overview>Browse and download local model folders. To change the LAN address or port, edit --publish in Advanced View under Extra Parameters.</Overview>
  <Category>AI: Tools:</Category>
  <WebUI>$webui</WebUI>
  <Icon>$icon</Icon>
  <ExtraParams>${extra[*]}</ExtraParams>
  <PostArgs>${command[*]}</PostArgs>
  <Config Name="Model library" Target="/models" Default="$library" Mode="rw" Description="One subfolder per model. The share must be writable by UID 99 and GID 100." Type="Path" Display="always" Required="true" Mask="false">$library</Config>
  <Config Name="Application files" Target="/app" Default="$app/web" Mode="ro" Description="Installed LocalFace code. Keep the original path for installer updates." Type="Path" Display="advanced" Required="true" Mask="false">$app/web</Config>
</Container>
XML

docker run -d --name localface --network bridge \
  --label net.unraid.docker.managed=dockerman \
  --label "net.unraid.docker.webui=$webui" --label "net.unraid.docker.icon=$icon" \
  --label net.unraid.docker.shell=sh "${extra[@]}" \
  -v "$app/web:/app:ro" -v "$library:/models:rw" "$image" "${command[@]}"
for attempt in {1..30}; do
  if curl -fsS --max-time 3 "http://$ip:$port/api/status" >/dev/null 2>&1; then
    (set -o noclobber; cat "$stage/my-localface.xml" > "$template")
    echo "Unraid template saved. Refresh the Docker tab for WebUI and Edit."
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
