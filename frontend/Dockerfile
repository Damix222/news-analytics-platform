# syntax=docker/dockerfile:1
# Build context is the repository root: the bundle imports the shared synthetic
# contract fixtures from data/fixtures/contracts/v0.2. Dockerfile.dockerignore
# next to this file limits the context to frontend sources and those fixtures.
#
# Digests verified with docker buildx imagetools inspect on 24.10.2026.
# Updating a digest is a separate reviewed change; --pull does not update it.
FROM node:22.22.0-bookworm-slim@sha256:dd9d21971ec4395903fa6143c2b9267d048ae01ca6d3ea96f16cb30df6187d94 AS node

# Opt-in target for inspecting exactly what Dockerfile.dockerignore sends to the builder.
FROM node AS context-audit
WORKDIR /context
COPY . .
CMD ["node", "-e", "const fs=require('fs'),p=require('path');const w=d=>fs.readdirSync(d,{withFileTypes:true}).flatMap(e=>e.isDirectory()?w(p.join(d,e.name)):[p.join(d,e.name)]);console.log(w('.').sort().join('\\n'))"]

FROM node AS build
# Public build-time settings only. Never pass secrets or LLM settings here:
# every VITE_* value ends up in the JavaScript bundle served to the browser.
# Empty VITE_API_BASE_URL = same origin, nginx forwards /api to the backend.
# Empty VITE_DEMO_ACTOR_ID = the user picks the demo role in the header.
ARG VITE_API_MODE=live
ARG VITE_API_BASE_URL=
ARG VITE_DEMO_ACTOR_ID=
ENV VITE_API_MODE=${VITE_API_MODE} \
    VITE_API_BASE_URL=${VITE_API_BASE_URL} \
    VITE_DEMO_ACTOR_ID=${VITE_DEMO_ACTOR_ID} \
    NPM_CONFIG_AUDIT=false \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_UPDATE_NOTIFIER=false
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY data/fixtures/contracts/v0.2/ /src/data/fixtures/contracts/v0.2/
COPY frontend/ ./
# npm run build = typecheck + vite build. The grep guards against a key that
# slipped into a VITE_* variable or a source file.
RUN npm run build \
    && ! grep -rIlE 'LLM_API_KEY|(^|[^A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}|BEGIN [A-Z ]*PRIVATE KEY' dist

FROM nginxinc/nginx-unprivileged:1.30.6-alpine@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03 AS runtime
COPY frontend/nginx/default.conf /etc/nginx/conf.d/default.conf
COPY frontend/nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY frontend/THIRD_PARTY_NOTICES.md /usr/share/doc/alfa-frontend/THIRD_PARTY_NOTICES.md
COPY --from=build /src/frontend/dist/ /usr/share/nginx/html/
# Base image already runs as the unprivileged nginx user (UID 101).
USER 101
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
