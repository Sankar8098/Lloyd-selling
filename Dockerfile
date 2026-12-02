FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-tam tesseract-ocr-osd poppler-utils && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py bills.py cloud.py migrate.py catalog.csv ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
