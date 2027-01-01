"""Finding photos and videos by what is in them, and the faces in them.

- models.py   the models that can be used, and downloading them
- worker.py   the process a model runs in, on its own: it is given pictures
              or words and answers with vectors (CLIP), or with faces
- client.py   starting that process, talking to it, and closing it when idle
- search.py   which model is used, each drive's vectors, the job that makes
              them, and searching them
- similar.py  photos that are the same picture at another size, quality or crop
- faces.py    reading the faces in pictures, with a model and process of its own
- finding.py  the jobs that look through a drive for faces, and photos passing by
- people.py   keeping the faces found in a drive, and whose they are
"""
