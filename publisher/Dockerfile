FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-cryptography git ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY publish.py test_publish.py ./
USER 65532
RUN python3 -B -m unittest
ENTRYPOINT ["python3","-B","publish.py"]
