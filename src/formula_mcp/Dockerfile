FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FORMULA_MCP_BIND=0.0.0.0

WORKDIR /app
COPY pyproject.toml .
COPY src/formula_mcp/src/ src/formula_mcp/src/
RUN pip install --no-cache-dir . \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin mcp

USER 10001
EXPOSE 8000
CMD ["formula-mcp"]
