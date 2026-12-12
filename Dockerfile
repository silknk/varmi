FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY varmi ./varmi
COPY data/price_refs.csv ./seed/price_refs.csv
# data/ kalıcı bir diske (volume) bağlanmalı; yoksa her yeniden başlatmada kayıtlar silinir.
# Railway: /app/data yoluna kalıcı disk (volume) bağlanır.
CMD ["sh", "-c", "mkdir -p data && [ -f data/price_refs.csv ] || cp seed/price_refs.csv data/; python -m varmi"]
