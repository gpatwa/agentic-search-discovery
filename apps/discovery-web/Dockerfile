FROM node:22-alpine AS builder

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# Optional Entra sign-in; all three empty means the app sends no token.
ARG VITE_ENTRA_CLIENT_ID=
ARG VITE_ENTRA_TENANT_ID=
ARG VITE_ENTRA_API_SCOPE=
# Optional sign-up page at /signup; empty mode means off.
ARG VITE_SIGNUP_MODE=
ARG VITE_SIGNUP_OIDC_ISSUER=
ARG VITE_SIGNUP_OIDC_CLIENT_ID=
ARG VITE_SIGNUP_OIDC_REDIRECT_URI=
ARG VITE_SIGNUP_OIDC_SCOPE=
ARG VITE_SIGNUP_QUICKSTART_URL=
RUN npm run build

FROM nginx:1.27-alpine
# The Content-Security-Policy in nginx.conf.template allows only the origins this build signs in against: the
# sign-up OIDC issuer, and Microsoft Entra when VITE_ENTRA_* is set. Pass the same build args as the builder stage.
ARG VITE_ENTRA_CLIENT_ID=
ARG VITE_ENTRA_TENANT_ID=
ARG VITE_ENTRA_API_SCOPE=
ARG VITE_SIGNUP_OIDC_ISSUER=
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
RUN set -eu; \
    connect=""; frame=""; \
    issuer_origin=$(printf '%s' "$VITE_SIGNUP_OIDC_ISSUER" | sed -nE 's#^(https?://[A-Za-z0-9.:_-]+)(/.*)?$#\1#p'); \
    if [ -n "$VITE_SIGNUP_OIDC_ISSUER" ] && [ -z "$issuer_origin" ]; then echo "VITE_SIGNUP_OIDC_ISSUER must be an http(s) URL" >&2; exit 1; fi; \
    connect="$issuer_origin"; \
    if [ -n "$VITE_ENTRA_CLIENT_ID" ] && [ -n "$VITE_ENTRA_TENANT_ID" ] && [ -n "$VITE_ENTRA_API_SCOPE" ]; then \
      connect="$connect https://login.microsoftonline.com"; frame="https://login.microsoftonline.com"; \
    fi; \
    sed -i "s#__CSP_CONNECT_ORIGINS__#$connect#; s#__CSP_FRAME_ORIGINS__#$frame#" /etc/nginx/templates/default.conf.template
COPY --from=builder /app/dist /usr/share/nginx/html

ENV DISCOVERY_API_HOST=discovery-api:8110
# Extra origins the browser may call (space-separated), added to connect-src at start-up.
ENV CSP_CONNECT_SRC_EXTRA=
EXPOSE 80
