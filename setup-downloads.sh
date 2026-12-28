#!/usr/bin/env bash
# Run in the Unraid console after updating LocalFace.
set +x +a
set -euo pipefail
umask 077
app=/mnt/user/appdata/localface
mount=$(docker container inspect localface -f '{{range .Mounts}}{{if eq .Destination "/app"}}{{.Source}}{{end}}{{end}}')
[[ "$mount" == "$app/web" && -f "$mount/hub_access.py" && ! -L "$app" && ! -L "$mount" ]] || { echo "Update the standard LocalFace installation first."; exit 1; }
[[ $# == 1 ]] || { echo "Use hf, pia or mullvad. Never include credentials in a command."; exit 1; }
case "${1:-}" in
  hf-remove)
    rm -f -- "$mount/.huggingface.key"
    echo "Hugging Face read token removed."
    exit 0;;
  hf)
    echo 'Only configure a read token if trusted Studio users may fetch approved models into the shared NAS library.'
    read -r -s -p 'Hugging Face read token (hidden): ' token </dev/tty; echo
    [[ "$token" =~ ^hf_[[:alnum:]]{8,}$ && ${#token} -le 503 ]] || { echo "Invalid token format."; exit 1; }
    temp=$(mktemp "$mount/.hf.XXXXXXXX")
    trap 'rm -f -- "$temp"' EXIT
    printf '%s' "$token" > "$temp"
    unset token
    chmod 400 "$temp"; chown 99:100 "$temp"
    mv -fT "$temp" "$mount/.huggingface.key"
    echo "Hugging Face account mode configured."
    exit 0;;
  pia|mullvad) provider=$1;;
  *) echo "Use hf, pia or mullvad."; exit 1;;
esac
name=localface-$provider
network=localface-downloads
if docker container inspect "$name" >/dev/null 2>&1; then
  echo "Container $name already exists. Review it in Docker before reconfiguring."; exit 1
fi
[[ -c /dev/net/tun ]] || { echo "Enable TUN on the host first."; exit 1; }
if ! docker network inspect "$network" >/dev/null 2>&1; then
 docker network create --driver bridge --label localface.downloads=yes "$network"
fi
[[ $(docker network inspect "$network" -f '{{index .Labels "localface.downloads"}}') == yes ]] || { echo "Unexpected network. Nothing changed."; exit 1; }
if ! docker network inspect "$network" -f '{{range .Containers}}{{println .Name}}{{end}}' | grep -qx localface; then
 docker network connect "$network" localface
fi
credentials=$(mktemp -d "$app/.$provider.XXXXXXXX")
trap 'if [[ -n "$credentials" ]]; then rm -f -- "$credentials"/{openvpn_user,openvpn_password,wireguard_private_key}; rmdir "$credentials"; fi' EXIT
if [[ $provider == pia ]]; then
 read -r -p "PIA VPN username: " user </dev/tty
 read -r -s -p "PIA VPN password (hidden): " secret </dev/tty; echo
 [[ -n "$user" && -n "$secret" ]]
 printf '%s' "$user" > "$credentials/openvpn_user"
 printf '%s' "$secret" > "$credentials/openvpn_password"
 options=(-e "VPN_SERVICE_PROVIDER=private internet access" -e VPN_TYPE=openvpn)
else
 read -r -p "Mullvad WireGuard IPv4 address with /32: " address </dev/tty
 read -r -s -p "WireGuard private key (hidden): " secret </dev/tty; echo
 [[ "$address" =~ ^10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}/32$ && "$secret" =~ ^[A-Za-z0-9/+]{43}=$ ]] || { echo 'Check your Mullvad configuration.';exit 1; }
 printf '%s' "$secret" > "$credentials/wireguard_private_key"
 options=(-e VPN_SERVICE_PROVIDER=mullvad -e VPN_TYPE=wireguard -e WIREGUARD_ADDRESSES="$address")
fi
unset secret
docker run -d --name "$name" --network "$network" --restart unless-stopped --cap-add NET_ADMIN --device /dev/net/tun:/dev/net/tun \
 -v "$credentials:/run/secrets:ro" -e HTTPPROXY=on -e HTTPPROXY_LOG=off -e FIREWALL=on -e FIREWALL_INPUT_PORTS=8888 "${options[@]}" qmcgaw/gluetun:v3.41.4
credentials=
for i in {1..60};do
 if [[ $(docker inspect "$name" -f '{{.State.Health.Status}}') == healthy ]]; then
   echo "$name is healthy. Select it in Studio."; exit 0
 fi
 sleep 2
done
echo "Check $name in Docker. No direct fallback is enabled."; exit 1
