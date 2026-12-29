ARG BASE
FROM ${BASE}
USER root
RUN apt-get update && apt-get install -y --no-install-recommends git python-is-python3 ripgrep && rm -rf /var/lib/apt/lists/*
ENV HOME=/home/node PI_CODING_AGENT_DIR=/home/node/agent PI_SKIP_VERSION_CHECK=1
WORKDIR /home/node/agent/npm
COPY package*.json ./
RUN npm ci --ignore-scripts --legacy-peer-deps --no-audit --no-fund \
 && chown -R node:node /home/node /app
WORKDIR /app
USER node
RUN git init -q && git add -A && git -c user.name=eval -c user.email=eval@localhost commit -qm baseline --allow-empty
CMD ["sleep","infinity"]
