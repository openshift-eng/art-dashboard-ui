FROM layered-rhcos:base
WORKDIR /app
COPY app.py ./
COPY scripts/dtk.sql scripts/
COPY rhcos_dashboard/ rhcos_dashboard/
COPY templates/ templates/
COPY static/ static/
USER 1001
RUN python -c "import app"
EXPOSE 8000
# History and inventory jobs share a process-local cache.
CMD ["gunicorn", "--bind", "127.0.0.1:8000", "--workers", "1", "--threads", "8", "app:app"]
