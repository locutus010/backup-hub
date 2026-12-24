# Unveränderte Proton-CLI in fester Version (MIT-Lizenz, siehe backup_hub/PROTON-CLI-LICENSE.txt). Die Prüfsumme steht auf https://proton.me/download/drive/cli/index.html
FROM python:3.13-slim AS cli
ADD https://proton.me/download/drive/cli/0.9.0/linux-x64/proton-drive /proton-drive
RUN echo "3533025ba69ae112b64e3e01fbcc1ad0688136a4043f6cf6a72886967d85fdcd9ec235479c2e113171614be5225bfba93427509a05ca5aa6071d924fa7e91ca8  /proton-drive" | sha512sum -c - \
    && chmod 0755 /proton-drive

FROM python:3.13-slim
LABEL org.opencontainers.image.source="https://github.com/locutus010/backup-hub" \
      org.opencontainers.image.description="NAS-Backup und Sync mit Proton Drive. Kein offizielles Programm von Proton."
COPY --from=cli /proton-drive /usr/local/bin/proton-drive
COPY . /src
RUN pip install --no-cache-dir /src && rm -rf /src

# Alles Veränderliche liegt unter /config, der Rest des Containers ist schreibgeschützt.
ENV BACKUP_HUB_CONFIG_DIR=/config \
    BACKUP_HUB_STATE_DIR=/config/state \
    BACKUP_HUB_NAS_ROOT=/nas \
    PROTON_DRIVE_CREDENTIALS_STORE=unsafe_file \
    HOME=/config/home \
    TMPDIR=/config/tmp \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Berlin
RUN mkdir /config /nas && chown 99:100 /config

# nobody:users, der übliche Eigentümer auf Unraid
USER 99:100
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=5)"]
CMD ["backup-hub", "web", "--host", "0.0.0.0"]
