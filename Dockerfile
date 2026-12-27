FROM python:3.13-slim
LABEL org.opencontainers.image.title="Everplayed" \
      org.opencontainers.image.description="Your own listening and watching history, from Spotify and Plex" \
      org.opencontainers.image.licenses="MIT"
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY everplayed ./everplayed
COPY entrypoint.sh /entrypoint.sh
RUN chmod 755 /entrypoint.sh && python -m compileall -q everplayed
ARG BUILD=
ENV EVERPLAYED_BUILD=$BUILD EVERPLAYED_DATA=/data PYTHONUNBUFFERED=1 HOME=/tmp
VOLUME /data
EXPOSE 8484
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8484/health', timeout=8)"]
ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "everplayed.main:app", "--host", "0.0.0.0", "--port", "8484", "--no-access-log"]
