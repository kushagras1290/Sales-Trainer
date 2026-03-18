# gunicorn_config.py
# Increase timeout for long OpenAI API calls

bind = "0.0.0.0:5000"
workers = 2
worker_class = "sync"
timeout = 240  # Increase from 30s to 120s for OpenAI API calls
keepalive = 5
errorlog = "-"
accesslog = "-"
loglevel = "info"
