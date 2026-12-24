FROM python:3.13-slim

LABEL org.opencontainers.image.source="https://github.com/mtstrong/homelab"
LABEL org.opencontainers.image.description="MyFitnessPal MCP server (github.com/Mason-Levyy/myfitnesspal-mcp)"

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# The session cookie (/data/config) and SQLite cache (/data/cache) live on the volume.
ENV XDG_CONFIG_HOME=/data/config \
    MFP_MCP_DATA_DIR=/data/cache \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8484

USER 1000:1000

ENTRYPOINT ["mfp-mcp"]
CMD ["--http", "--host", "0.0.0.0", "--port", "8484"]
