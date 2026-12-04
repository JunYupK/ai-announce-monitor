FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

COPY pyproject.toml ./
COPY app ./app
COPY config.yaml ./

RUN pip install --no-cache-dir . \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 monitor \
    && mkdir -p /app/data \
    && chown -R monitor:monitor /app /ms-playwright

USER monitor

EXPOSE 8090

CMD ["uvicorn","app.main:create_app","--factory","--host","0.0.0.0","--port","8090"]
