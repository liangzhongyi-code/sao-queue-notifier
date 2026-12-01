FROM python:3.12-slim

WORKDIR /app

COPY bot.py /app/bot.py

RUN mkdir -p /app/data

ENV PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=18765 \
    DATA_DIR=/app/data

EXPOSE 18765

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18765/health', timeout=3)" || exit 1

CMD ["python", "-u", "/app/bot.py"]
