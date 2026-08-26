FROM python:3.12-slim AS base

# Non-root by default; the exporter needs no write access anywhere.
RUN useradd --create-home --uid 10001 exporter

WORKDIR /srv

COPY app/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER exporter
EXPOSE 9109

# Config is mounted from a ConfigMap; see deploy/k8s/manifests.yaml
ENV CONFIG_PATH=/etc/cost-exporter/config.yaml

ENTRYPOINT ["python", "-m", "app.exporter"]
