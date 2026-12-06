FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Patch OS-level packages at build time, like the patient image
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

RUN groupadd -r agents && useradd -r -g agents agents

WORKDIR /app

COPY requirements.lock.txt .
RUN pip install --no-cache-dir --upgrade pip setuptools && \
    pip install --no-cache-dir -r requirements.lock.txt

# Only the modules the hosted agents need. The laptop tools (run_incident.py, score.py) and the tests stay out.
COPY approval_gate.py incident_agents.py incident_store.py investigate.py investigator_prompt.py pipeline.py report.py runtime_app.py runtime_config.py runtime_main.py ./

RUN chown -R agents:agents /app
USER agents

EXPOSE 8080

CMD ["python", "runtime_main.py"]
