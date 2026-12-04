FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# 1) 의존성만 설치(코드가 바뀌어도 이 레이어는 캐시됨)
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# 2) Chromium (비루트 사용자가 읽을 수 있게 같은 레이어에서 권한 설정)
RUN python -m playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright \
    && rm -rf /var/lib/apt/lists/*

# 3) 앱 코드는 /app 에서 직접 실행(패키지로 설치하지 않음)
COPY app ./app
COPY config.yaml ./
RUN python -c "import app.web, pathlib; p=pathlib.Path(app.web.__file__).parent; assert (p/'templates/index.html').exists() and (p/'static/app.js').exists()"

RUN useradd --create-home --uid 1000 monitor \
    && mkdir -p /app/data \
    && chown monitor:monitor /app/data

USER monitor

EXPOSE 8090

CMD ["uvicorn","app.main:create_app","--factory","--host","0.0.0.0","--port","8090","--timeout-graceful-shutdown","5"]
