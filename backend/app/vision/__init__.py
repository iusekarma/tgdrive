"""Finding photos and videos by what is in them.

- models.py   the models that can be used, and downloading them
- worker.py   the process a model runs in, on its own: it is given pictures
              or words and answers with vectors (CLIP)
- client.py   starting that process, talking to it, and closing it when idle
- search.py   which model is used, each drive's vectors, the job that makes
              them, and searching them
"""
