FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV INDENTURE_VAR=/data INDENTURE_DEV=0
VOLUME /data
EXPOSE 8000
CMD ["uvicorn", "indenture.factory:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
