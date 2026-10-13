FROM python:3.11-slim

WORKDIR /app

COPY requirements-railway.txt .
RUN pip install --no-cache-dir -r requirements-railway.txt

COPY . .

ENV PORT=8732
ENV PYTHONUNBUFFERED=1
ENV RAILWAY=1

EXPOSE $PORT

CMD python main_railway.py
