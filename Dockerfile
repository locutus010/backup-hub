# Die CLIs von Proton und Filen sind nicht dabei. Backup Hub lädt sie auf Knopfdruck nach /config/cli.
FROM python:3.13-slim
LABEL org.opencontainers.image.source="https://github.com/locutus010/backup-hub" \
      org.opencontainers.image.description="NAS-Backup und Sync mit Proton Drive und Filen. Kein offizielles Programm der Anbieter."
COPY . /src
RUN pip install --no-cache-dir /src && rm -rf /src

# Alles Veränderliche liegt unter /config, der Rest des Containers ist schreibgeschützt.
ENV BACKUP_HUB_CONFIG_DIR=/config \
    BACKUP_HUB_STATE_DIR=/config/state \
    BACKUP_HUB_NAS_ROOT=/nas \
    BACKUP_HUB_DISK_ROOT=/offline \
    PROTON_DRIVE_CREDENTIALS_STORE=unsafe_file \
    FILEN_CLI_DATA_DIR=/config/filen \
    HOME=/config/home \
    TMPDIR=/config/tmp \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Berlin
RUN mkdir /config /nas /offline && chown 99:100 /config

# nobody:users, der übliche Eigentümer auf Unraid
USER 99:100
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=5)"]
CMD ["backup-hub", "web", "--host", "0.0.0.0"]
