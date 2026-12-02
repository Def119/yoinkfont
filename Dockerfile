FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .
ENV YOINKFONT_DATA=/data
CMD ["python", "-m", "uvicorn", "yoinkfont.api:app", "--factory", "--host", "0.0.0.0"]
