# Proton-CLI in fester Version. Die Prüfsumme steht auf https://proton.me/download/drive/cli/index.html
FROM python:3.13-slim AS cli
ADD https://proton.me/download/drive/cli/0.9.0/linux-x64/proton-drive /proton-drive
RUN echo "3533025ba69ae112b64e3e01fbcc1ad0688136a4043f6cf6a72886967d85fdcd9ec235479c2e113171614be5225bfba93427509a05ca5aa6071d924fa7e91ca8  /proton-drive" | sha512sum -c - \
    && chmod 0755 /proton-drive

FROM python:3.13-slim
COPY --from=cli /proton-drive /usr/local/bin/proton-drive
COPY . /src
RUN pip install --no-cache-dir /src && rm -rf /src

# Alles Veränderliche liegt unter /config, der Rest des Containers ist schreibgeschützt.
ENV PROTONBACK_CONFIG_DIR=/config \
    PROTONBACK_STATE_DIR=/config/state \
    PROTONBACK_NAS_ROOT=/nas \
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
CMD ["protonback", "web", "--host", "0.0.0.0"]
