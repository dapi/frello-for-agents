FROM node:24-bookworm-slim AS node
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-seccomp python3-yaml python3-pip ruby ruby-minitest && rm -rf /var/lib/apt/lists/*
RUN pip3 install --break-system-packages --no-cache-dir --only-binary=:all: tree-sitter==0.20.4 tree-sitter-languages==1.10.2
RUN apt-get update && apt-get install -y --no-install-recommends rustc gcc libc6-dev golang-go ruby-rails && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY plugins/cassettes/*.py /source/
COPY runner/runner.py runner/check.py runner/fleet.py runner/sandbox.py runner/profiles.py /opt/
ARG BASE
ENV BASE=$BASE
USER 65532
RUN python3 -IB /opt/runner.py --self-test
CMD ["python3","-IB","/opt/runner.py"]
