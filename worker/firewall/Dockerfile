# syntax=docker/dockerfile:1

# Fail-closed firewall sidecar for the execution worker. It shares the worker's
# network namespace, holds the stack's only NET_ADMIN capability, verifies the
# kernel ruleset, and refreshes a timestamp/counter lease for the worker.
FROM python:3.12-slim-bookworm

RUN apt-get update \
  && apt-get install -y --no-install-recommends iptables iproute2 \
  && rm -rf /var/lib/apt/lists/*

COPY firewall/entrypoint.py /opt/firewall/entrypoint.py
COPY src/skill_worker/__init__.py src/skill_worker/firewall.py src/skill_worker/lease.py /opt/firewall/src/skill_worker/
RUN chmod -R a+rX /opt/firewall \
  && mkdir -p /run/worker-firewall \
  && chmod 755 /run/worker-firewall

HEALTHCHECK --interval=2s --timeout=3s --start-period=5s --retries=5 \
  CMD ["python", "-I", "/opt/firewall/entrypoint.py", "healthcheck"]

CMD ["python", "-I", "/opt/firewall/entrypoint.py", "run"]
