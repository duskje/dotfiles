FROM python:3.12-slim

RUN pip install --no-cache-dir pocket-tts

ENV HF_HOME=/cache/huggingface
EXPOSE 8000

CMD ["pocket-tts", "serve", "--host", "0.0.0.0", "--port", "8000"]
