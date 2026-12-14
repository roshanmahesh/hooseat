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

EXPOSE 8000
# --proxy-headers: behind the ALB, take the client IP from X-Forwarded-For so
# per-IP rate limits see real clients, not the load balancer. Trusting any
# forwarder is safe only because the task's security group admits traffic
# from the ALB alone.
# --timeout-keep-alive 75: longer than the ALB's 60 s idle timeout. If the app
# closed idle keep-alive connections first, the ALB could send a request down
# a socket the app just closed and return a 502 (AWS's documented guidance).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-keep-alive", "75"]
