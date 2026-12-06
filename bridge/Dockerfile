FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 DISPLAY=:99 CHROMIUM_EXECUTABLE=/usr/bin/chromium
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg chromium xvfb x11vnc novnc websockify openbox supervisor fonts-liberation ca-certificates tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 companion \
    && mkdir -p /var/spool/blackbox /var/lib/blackbox /var/lib/blackbox-browser /tmp/blackbox-logs \
    && chown -R companion:companion /app /var/spool/blackbox /var/lib/blackbox /var/lib/blackbox-browser /tmp/blackbox-logs
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 libnss3-tools && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py inventory.py companion.py portal.py operator_auth.py local_metadata.py assets.py apple_representations.py media_intelligence.py native_agents.py native_metadata.py metadata_observations.py metadata_proposals.py metadata_comparison.py metadata_authorizations.py retrieval.py curation.py progressive.py production.py playback_plan.py playback_sessions.py render_plan.py render_request.py media_preflight.py capability_inspection.py perception.py quality.py semantic_tags.py preview_cache.py blackbox_destination.py /app/
COPY policies/ /app/policies/
COPY supervisord.conf /app/supervisord.conf
USER companion
EXPOSE 8795 6080
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["supervisord", "-c", "/app/supervisord.conf"]
