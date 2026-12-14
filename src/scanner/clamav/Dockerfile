FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends clamav-daemon clamav-freshclam ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY clamd.conf freshclam.conf /etc/clamav/
COPY entrypoint.sh healthcheck.sh /usr/local/bin/
# Bake signatures into the image: fast task start-up and friendly to the ClamAV CDN rate limits.
RUN chmod 0755 /usr/local/bin/entrypoint.sh /usr/local/bin/healthcheck.sh \
 && mkdir -p /run/clamav && chown -R clamav:clamav /run/clamav /var/lib/clamav \
 && freshclam --stdout
USER clamav
EXPOSE 3310
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
