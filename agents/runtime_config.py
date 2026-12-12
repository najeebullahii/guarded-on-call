"""Settings and log hygiene for the hosted agents (Stage 9). Standard library only, so it is tested without AWS."""
import re

DEFAULT_WAIT_SECONDS = 600
MIN_WAIT_SECONDS, MAX_WAIT_SECONDS = 30, 900
HOST_MODES = ("runtime", "poll")  # runtime: AgentCore wakes the agents up. poll: they read the table (ECS).
DEFAULT_POLL_SECONDS = 10
MIN_POLL_SECONDS, MAX_POLL_SECONDS = 5, 60
ACCOUNT_RE = re.compile(r"\b\d{12}\b")


class ConfigError(ValueError):
    """A setting is missing or wrong."""


def load_config(environ):
    """Read the settings from the environment (Terraform sets them on the runtime). Raises ConfigError."""
    url = str(environ.get("GATEWAY_URL", "")).strip()
    if not url:
        raise ConfigError("GATEWAY_URL is not set")
    if not url.startswith("https://") or re.search(r"\s", url) or len(url) > 300:
        raise ConfigError("GATEWAY_URL must be one https address")
    raw = environ.get("APPROVAL_WAIT_SECONDS")
    if raw is None or str(raw).strip() == "":
        wait = DEFAULT_WAIT_SECONDS
    else:
        try:
            wait = int(str(raw).strip())
        except ValueError:
            raise ConfigError("APPROVAL_WAIT_SECONDS must be a whole number") from None
        if not MIN_WAIT_SECONDS <= wait <= MAX_WAIT_SECONDS:
            raise ConfigError("APPROVAL_WAIT_SECONDS must be from %d to %d" % (MIN_WAIT_SECONDS, MAX_WAIT_SECONDS))
    return {"gateway_url": url, "approval_wait_seconds": wait}


def load_host_settings(environ):
    """How the agents are started (HOST_MODE) and how often poll mode reads the table (POLL_SECONDS). Raises ConfigError."""
    mode = str(environ.get("HOST_MODE", "")).strip() or "runtime"
    if mode not in HOST_MODES:
        raise ConfigError("HOST_MODE must be runtime or poll")
    raw = str(environ.get("POLL_SECONDS", "")).strip()
    if not raw:
        return {"mode": mode, "poll_seconds": DEFAULT_POLL_SECONDS}
    try:
        seconds = int(raw)
    except ValueError:
        raise ConfigError("POLL_SECONDS must be a whole number") from None
    if not MIN_POLL_SECONDS <= seconds <= MAX_POLL_SECONDS:
        raise ConfigError("POLL_SECONDS must be from %d to %d" % (MIN_POLL_SECONDS, MAX_POLL_SECONDS))
    return {"mode": mode, "poll_seconds": seconds}


class Redactor:
    """Hides secrets and account numbers in the text that goes to the logs."""

    def __init__(self):
        self._secrets = []

    def add(self, secret):
        secret = str(secret or "")
        if len(secret) >= 8 and secret not in self._secrets:
            self._secrets.append(secret)

    def __call__(self, text):
        text = str(text)
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return ACCOUNT_RE.sub("ACCOUNT", text)
