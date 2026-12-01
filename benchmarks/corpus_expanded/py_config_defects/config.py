"""Deployment configuration."""

DEBUG = True
SECRET_KEY = "changeme-in-prod"
SESSION_COOKIE_SECURE = False
VERIFY_TLS = False

def service_url(env):
    if env == "prod":
        return "https://internal.example.com"
    return "http://localhost:9000"
