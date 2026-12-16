# --- Stage 1: build the React frontend -----------------------------------------
# $BUILDPLATFORM: run Node natively on the build machine (an arm64 Mac building
# the amd64 image skips QEMU emulation here). The output is static files, so
# the architecture it's built on doesn't matter.
FROM --platform=$BUILDPLATFORM node:22-alpine AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- Stage 2: the API, which also serves the built frontend -------------------
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

ARG INSTALL_DEV=false
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements.txt \
    && if [ "$INSTALL_DEV" = "true" ]; then pip install -r requirements-dev.txt; fi

COPY . .
# Outside /app on purpose: docker-compose bind-mounts the source over /app in
# dev, which would hide a build placed there.
COPY --from=frontend /frontend/dist /srv/frontend
ENV FRONTEND_DIST=/srv/frontend

EXPOSE 8000
# --proxy-headers: behind the ALB, take the client IP from X-Forwarded-For so
# per-IP rate limits see real clients, not the load balancer. Trusting any
# forwarder is safe only because the task's security group admits traffic
# from the ALB alone.
# --timeout-keep-alive 75: longer than the ALB's 60 s idle timeout. If the app
# closed idle keep-alive connections first, the ALB could send a request down
# a socket the app just closed and return a 502 (AWS's documented guidance).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-keep-alive", "75"]
