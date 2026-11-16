FROM python@sha256:84fa927127b46670e768371d1ad1be271d57ba93a6fbb3479045c7c6c452432f
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DBT_SEND_ANONYMOUS_USAGE_STATS=false DO_NOT_TRACK=1
WORKDIR /app
COPY requirements.lock requirements.in pyproject.toml ./
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock
COPY demo_environment ./demo_environment
COPY semantic ./semantic
RUN python -m pip install --no-deps --no-build-isolation .
EXPOSE 8787
ENTRYPOINT ["python", "-m", "demo_environment"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8787"]
