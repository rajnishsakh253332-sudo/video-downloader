FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg aria2 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir -U yt-dlp

COPY . .

ENV PORT=5000
EXPOSE 5000

# NOTE: -w 1 (not 2) — progress_store in-memory hai; 2 workers me progress/file
# request dusre worker par ja sakti hai aur task nahi milega. Threads 8 rakhe hain.
CMD ["sh", "-c", "gunicorn -w 1 --threads 8 -b 0.0.0.0:${PORT:-5000} --timeout 600 app:app"]
