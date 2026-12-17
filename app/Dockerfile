FROM python:3.12-slim

# Работаем не от root: если в обработчике найдётся ошибка, у взломщика будет меньше прав.
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY server.py .
USER app

ENV APP_ENV=production HOST=0.0.0.0 PORT=8000 TRUST_PROXY=1 PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2)"
CMD ["python", "server.py"]
