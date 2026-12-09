# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data INBOX_DIR=/app/invoices ACCOUNTING_API_URL=http://accounting-api:8080
WORKDIR /app
# Japanese fonts: many supplier PDFs do not embed their CJK font. Without a system font, pdfium renders
# the Japanese text blank and drops characters from the text layer (seen in the first Docker run).
RUN apt-get update && apt-get install -y --no-install-recommends fonts-ipafont-gothic fonts-ipafont-mincho \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY invoice_intake ./invoice_intake
COPY accounting_api.py ./
COPY invoices ./invoices
COPY benchmark/results/summary.json benchmark/results/per_document.json ./benchmark/results/
COPY scripts/check_render.py ./scripts/check_render.py
# Fail the build if Japanese text does not render (guards against the font problem above)
RUN python scripts/check_render.py invoices/invoice_01.pdf
RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown app /data
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz', timeout=4)"
CMD ["python", "-m", "invoice_intake", "serve", "--port", "8000"]
