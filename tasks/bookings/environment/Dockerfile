FROM node:22-bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends bash ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/pi
COPY package.json package-lock.json ./
# Pins @earendil-works/pi-coding-agent@1.12.0 and uses its frozen dependency graph.
RUN npm ci --omit=dev --registry=https://registry.npmjs.org/ --no-audit --no-fund \
    && ln -s /opt/pi/node_modules/.bin/pi /usr/local/bin/pi
WORKDIR /app
COPY project/ ./
