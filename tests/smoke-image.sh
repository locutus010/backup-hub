#!/bin/bash
# Startet das Image genau mit der ausgelieferten compose.yaml und prüft es von außen. Nur für den Bau auf GitHub gedacht:
# legt /mnt/user an. Braucht kein Konto bei Proton oder Filen, lädt aber deren echte CLIs.
set -euo pipefail
[[ ${CI:-} == true ]] || { echo "Nur im CI ausführen, das Skript legt Ordner unter /mnt/user an." >&2; exit 1; }
cd "$(dirname "$0")/.."
trap 'code=$?; if ((code)); then docker logs backup-hub 2>&1 | tail -40; fi; docker compose down -t 20; exit $code' EXIT

sudo mkdir -p /mnt/user/appdata/backup-hub /mnt/user/Fotos /mnt/user/Dokumente
sudo chown 99:100 /mnt/user/appdata/backup-hub /mnt/user/Dokumente
docker compose up -d --pull never
wait_healthy() {
  for _ in $(seq 60); do curl -fs http://127.0.0.1:8765/health >/dev/null && return; sleep 1; done
  echo "Der Dienst antwortet nicht." >&2; return 1
}
wait_healthy

echo "Passwort festlegen, Freigaben sehen"
code=$(docker logs backup-hub 2>&1 | sed -n 's/.*Einmalcode für die erste Anmeldung: //p')
jar=$(mktemp)
call() { curl -fsS -b "$jar" -c "$jar" -H 'Origin: http://127.0.0.1:8765' -H 'Content-Type: application/json' "$@"; }
call -d "{\"code\": \"$code\", \"password\": \"nur-fuer-diesen-test\"}" http://127.0.0.1:8765/api/setup >/dev/null
folders=$(call http://127.0.0.1:8765/api/folders/nas)
[[ $folders == *Fotos* && $folders == *Dokumente* ]] || { echo "$folders"; exit 1; }

echo "Beide CLIs laden, sie laufen und verlangen eine Anmeldung"
cloud() { call http://127.0.0.1:8765/api/clouds | jq -r ".$1"; }
for id in proton filen; do
  [[ $(cloud "$id.cli.source") == none ]]
  call -d '{"version": "tested"}' "http://127.0.0.1:8765/api/clouds/$id/cli" >/dev/null
done
for id in proton filen; do
  for _ in $(seq 180); do [[ $(cloud "$id.install.state") == loading ]] || break; sleep 1; done
  [[ $(cloud "$id.cli.source") == managed ]] || { cloud "$id.install.message" >&2; exit 1; }
  for _ in $(seq 60); do [[ $(cloud "$id.connection.connected") == false ]] && break; sleep 1; done
  cloud "$id.connection.message" | grep 'ist nicht verbunden'
done
docker exec backup-hub /config/cli/proton/aktiv/proton-drive version | grep 'cli-drive@0\.9\.0'
docker exec backup-hub /config/cli/filen/aktiv/filen --skip-update --help >/dev/null

echo "Rechte: kein root, System und Backup-Quelle schreibgeschützt, Sync-Ordner beschreibbar"
[[ $(docker exec backup-hub id -u) == 99 ]]
for file in /usr/x /nas/Fotos/x; do
  if docker exec backup-hub touch "$file" 2>/dev/null; then echo "$file ist beschreibbar" >&2; exit 1; fi
done
docker exec backup-hub touch /nas/Dokumente/x

echo "Neustart: Passwort, Sitzung und CLIs bleiben, Beenden geht ohne Abschuss"
docker compose stop
[[ $(docker inspect -f '{{.State.ExitCode}}' backup-hub) == 0 ]]
docker compose up -d --pull never
wait_healthy
[[ $(cloud proton.cli.version) == 0.9.0 && $(cloud filen.cli.version) == 0.0.36 ]]
echo "Alles in Ordnung"
