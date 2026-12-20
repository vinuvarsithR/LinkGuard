# LinkGuard server image (rules only; add the trained models by mounting ./models).
#   docker build -t linkguard .
#   docker run -p 8000:8000 -e LINKGUARD_API_KEY=change-me -v /path/to/docs:/docs:ro \
#              -v linkguard-data:/app/workspace -v $PWD/models:/app/models:ro linkguard
# In the UI choose "Live web" and type /docs as the folder.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LINKGUARD_HOST=0.0.0.0 LINKGUARD_PORT=8000
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m linkguard && mkdir -p workspace && chown -R linkguard /app
USER linkguard
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["python", "server.py"]
