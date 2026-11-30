FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY --chown=10001:10001 tools/lan_server.py ./tools/lan_server.py
COPY --chown=10001:10001 www ./www

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/', timeout=2)" || exit 1

CMD ["python", "tools/lan_server.py", "--www", "/app/www", "--host", "0.0.0.0", "--port", "8000"]
