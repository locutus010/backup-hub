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

echo "Festplatte: nach dem Start angeschlossen, gesichert, sauber ausgehängt"
sudo mkdir -p /mnt/disks
sudo mount -t tmpfs -o size=1m disks /mnt/disks
sudo mount --make-shared /mnt/disks
echo "Inhalt" | sudo tee /mnt/user/Fotos/bild.jpg >/dev/null
docker compose -f compose.yaml -f tests/compose-offline.yaml up -d --pull never
wait_healthy
state() { call http://127.0.0.1:8765/api/status | jq -r "$1"; }
until_state() { for _ in $(seq 60); do [[ $(state "$1") == "$2" ]] && return; sleep 1; done; state . >&2; return 1; }
[[ $(state '.disks | "\(.mapped) \(.found | length)"') == "true 0" ]]
try_disk() {  # Name, Befehl zum Formatieren, Optionen zum Einhängen
  truncate -s 600M "/tmp/$1.img"
  $2 "/tmp/$1.img" >/dev/null
  sudo mkdir -p "/mnt/disks/$1"
  sudo mount -o "loop$3" "/tmp/$1.img" "/mnt/disks/$1"
  [[ -n $3 ]] || sudo chown 99:100 "/mnt/disks/$1"
  until_state '.disks.found[].name' "$1"
  id=$(call -d "{\"name\": \"$1\"}" http://127.0.0.1:8765/api/disks | jq -r .id)
  job=$(call -d "{\"kind\": \"backup\", \"name\": \"$1\", \"local_path\": \"/nas/Fotos\", \"remote_path\": \"$1\", \"schedule\": \"connect\",
    \"paused\": false, \"keep_days\": 90, \"cloud\": \"disk\", \"disk\": \"$id\"}" http://127.0.0.1:8765/api/jobs | jq -r .id)
  call -d '{}' "http://127.0.0.1:8765/api/jobs/$job/run" >/dev/null
  until_state ".jobs[] | select(.id == \"$job\") | .last_run.status" ok
  cmp "/mnt/disks/$1/backup-hub/aktuell/$1/bild.jpg" /mnt/user/Fotos/bild.jpg
  sudo umount "/mnt/disks/$1"  # scheitert, wenn der Container sie noch festhält
  until_state '.disks.found | length' 0
  echo "Fassung zwei von $1" | sudo tee /mnt/user/Fotos/bild.jpg >/dev/null
  sudo mount -o "loop$3" "/tmp/$1.img" "/mnt/disks/$1"
  for _ in $(seq 60); do cmp -s "/mnt/disks/$1/backup-hub/aktuell/$1/bild.jpg" /mnt/user/Fotos/bild.jpg && break; sleep 1; done
  cmp "/mnt/disks/$1/backup-hub/aktuell/$1/bild.jpg" /mnt/user/Fotos/bild.jpg  # von selbst beim Anschließen
  [[ $(sudo find "/mnt/disks/$1/backup-hub/alte-versionen" -name bild.jpg | wc -l) == 1 ]]
  until_state '[.jobs[].state] | unique | join(",")' idle
  sudo umount "/mnt/disks/$1"
  until_state '.disks.found | length' 0
  echo "$1: in Ordnung"
}
try_disk ext4 "mkfs.ext4 -q" ""
if sudo apt-get install -y exfatprogs >/dev/null 2>&1 && sudo modprobe exfat 2>/dev/null; then
  try_disk exfat mkfs.exfat ",uid=99,gid=100"
else
  echo "exFAT: hier nicht möglich, übersprungen"
fi
[[ $(docker exec backup-hub find /offline -type f | wc -l) == 0 ]]  # nichts landete im Arbeitsspeicher
echo "Alles in Ordnung"
