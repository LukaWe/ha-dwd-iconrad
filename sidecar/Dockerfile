# glibc base so imagecodecs (libaec/CCSDS) installs from a prebuilt wheel — no compiler.
FROM python:3.12-slim

# DejaVu gives the rendered map legends correct German umlauts (ä/ö/ü/ß);
# the slim base ships no TTF and Pillow's fallback lacks those glyphs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ruc_service.py map_render.py ./

EXPOSE 8092
ENV RUC_PORT=8092
# Default timezone for the map labels; override via compose (TZ=…).
ENV TZ=Europe/Berlin
HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8092/health',timeout=5)" || exit 1

CMD ["python", "-u", "ruc_service.py"]
