"""Settings and log hygiene for the hosted agents (Stage 9). Standard library only, so it is tested without AWS."""
import re

DEFAULT_WAIT_SECONDS = 600
MIN_WAIT_SECONDS, MAX_WAIT_SECONDS = 30, 900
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
