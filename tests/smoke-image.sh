#!/bin/bash
# Startet das Image genau mit der ausgelieferten compose.yaml und prüft es von außen. Nur für den Bau auf GitHub gedacht:
# legt /mnt/user an. Braucht kein Proton-Konto.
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

echo "Proton-CLI läuft und verlangt eine Anmeldung"
docker exec backup-hub proton-drive version | grep 'cli-drive@0\.9\.0'
said=$(docker exec backup-hub proton-drive filesystem list /my-files 2>&1 || true)
grep -q 'You need to login first' <<<"$said" || { echo "$said"; exit 1; }

echo "Passwort festlegen, Freigaben sehen"
code=$(docker logs backup-hub 2>&1 | sed -n 's/.*Einmalcode für die erste Anmeldung: //p')
jar=$(mktemp)
call() { curl -fsS -b "$jar" -c "$jar" -H 'Origin: http://127.0.0.1:8765' -H 'Content-Type: application/json' "$@"; }
call -d "{\"code\": \"$code\", \"password\": \"nur-fuer-diesen-test\"}" http://127.0.0.1:8765/api/setup >/dev/null
folders=$(call http://127.0.0.1:8765/api/folders/nas)
[[ $folders == *Fotos* && $folders == *Dokumente* ]] || { echo "$folders"; exit 1; }

echo "Rechte: kein root, System und Backup-Quelle schreibgeschützt, Sync-Ordner beschreibbar"
[[ $(docker exec backup-hub id -u) == 99 ]]
for file in /usr/x /nas/Fotos/x; do
  if docker exec backup-hub touch "$file" 2>/dev/null; then echo "$file ist beschreibbar" >&2; exit 1; fi
done
docker exec backup-hub touch /nas/Dokumente/x

echo "Neustart: Passwort und Sitzung bleiben, Beenden geht ohne Abschuss"
docker compose stop
[[ $(docker inspect -f '{{.State.ExitCode}}' backup-hub) == 0 ]]
docker compose up -d --pull never
wait_healthy
call http://127.0.0.1:8765/api/status >/dev/null
echo "Alles in Ordnung"
