# The scheduled daily update. See README.md for the volume, the environment and the checks.
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

# netcat-openbsd is there for an ssh ProxyCommand.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git netcat-openbsd openssh-client tini \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 app \
 && mkdir /data

COPY known_hosts /etc/ssh/ssh_known_hosts
COPY --chmod=755 entrypoint.sh /usr/local/bin/arxiv-daily
COPY scheduler.py /app/scheduler.py

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# Unhealthy after 20 minutes of failure, so one failed check that the next one repairs stays quiet.
HEALTHCHECK --interval=5m --timeout=30s --retries=4 CMD ["arxiv-daily", "status"]

ENTRYPOINT ["tini", "--", "arxiv-daily"]
CMD ["serve"]
