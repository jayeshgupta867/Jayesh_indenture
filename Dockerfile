FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV INDENTURE_VAR=/data INDENTURE_DEV=0
EXPOSE 8000
# Render (and most hosts) pass the port in $PORT; locally it defaults to 8000.
CMD ["sh", "-c", "uvicorn indenture.factory:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
