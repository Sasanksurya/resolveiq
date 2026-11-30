# Frontend image: Vite build served by unprivileged nginx (uid 101, port 8080).
# nginx also does what the Vite dev proxy did: /v1 -> gateway, and /intake/complaints ->
# gateway /v1/complaints with the bank API key added on the server (never from the browser).

# ---- build ----
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npx vite build

# ---- runtime ----
FROM nginxinc/nginx-unprivileged:1.27-alpine
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
# GATEWAY_URL and BANK_API_KEY are filled in by envsubst when the container starts.
ENV GATEWAY_URL=http://gateway-api:8000 NGINX_ENVSUBST_FILTER="^(GATEWAY_URL|BANK_API_KEY)$"
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
