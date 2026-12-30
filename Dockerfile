FROM python:3.12-slim

# Minimal read-only CLI tools used by default commands.json and profiles/
RUN apt-get update && apt-get install -y --no-install-recommends \
    coreutils \
    file \
    findutils \
    git \
    grep \
    jq \
    procps \
    && rm -rf /var/lib/apt/lists/*

# Non-root user + workspace mount point
RUN useradd -m -u 1000 agent && \
    mkdir -p /opt/tiny-agent /home/agent/.config/tiny-agent /workspace && \
    chown -R agent:agent /home/agent /workspace

# Copy zero-dependency package and default allowlist profiles (read-only for agent user)
COPY src/ /opt/tiny-agent/src/
COPY profiles/ /opt/tiny-agent/profiles/
COPY commands.json /home/agent/.config/tiny-agent/commands.json

USER agent
WORKDIR /workspace

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/tiny-agent/src \
    HOME=/home/agent

ENTRYPOINT ["python", "-m", "tiny_agent"]
CMD ["--help"]
