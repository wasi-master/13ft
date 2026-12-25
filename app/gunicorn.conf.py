from os import environ

# https://docs.gunicorn.org/en/stable/settings.html#settings
bind = f"0.0.0.0:{environ.get('PORT', 5000)}"

# The page cache and the running jobs live in memory, so there has to be exactly
# one worker process. Threads let it serve other visitors during a fetch, and
# keep gunicorn from killing the worker when a fetch takes longer than 30 seconds.
workers = 1
worker_class = "gthread"
threads = int(environ.get("THREADS", 16))
