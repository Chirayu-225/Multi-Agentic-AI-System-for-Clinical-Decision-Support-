# Metrics dashboard: reads gold Parquet only (mounted read-only), aggregates only.
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY data/requirements-dashboard.txt /tmp/req.txt
RUN pip install --no-cache-dir -r /tmp/req.txt && useradd --create-home --uid 10001 dash
COPY data/dashboard /app
USER dash
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health')"
CMD ["streamlit", "run", "Home.py", "--server.address=0.0.0.0", "--server.port=8501", \
     "--server.headless=true", "--browser.gatherUsageStats=false"]
