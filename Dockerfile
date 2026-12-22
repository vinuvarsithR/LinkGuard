# LinkGuard server image (rules only; add the trained models by mounting ./models).
#   docker build -t linkguard .
#   docker run --name linkguard -p 8000:8000 -v /path/to/docs:/docs:ro \
#              -v linkguard-data:/app/workspace -v $PWD/models:/app/models:ro linkguard
#   docker logs linkguard          shows the setup code for the first admin account
# Then open http://localhost:8000 and type /docs as the folder to scan. TEAM.md, "Docker", has the version with https.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LINKGUARD_HOST=0.0.0.0 LINKGUARD_PORT=8000
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Optional: a headless browser for pages built with JavaScript (adds ~400 MB). Build with --build-arg BROWSER=1
ARG BROWSER=0
RUN if [ "$BROWSER" = "1" ]; then pip install --no-cache-dir playwright && \
        PLAYWRIGHT_BROWSERS_PATH=/opt/pw python -m playwright install --with-deps chromium; fi
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw
# Optional: the library for the small language model that explains suggestions. Build with --build-arg EXPLAINER=1.
# The model itself comes with the mounted ./models (download it there with: python -m pipeline.get_explainer)
ARG EXPLAINER=0
COPY requirements-llm.txt .
RUN if [ "$EXPLAINER" = "1" ]; then apt-get update && apt-get install -y --no-install-recommends libgomp1 && \
        rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir -r requirements-llm.txt; fi
COPY . .
RUN useradd -m linkguard && mkdir -p workspace && chown -R linkguard /app
USER linkguard
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["python", "server.py"]
