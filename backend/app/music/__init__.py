"""The music library: songs found in a drive's chosen folders, grouped into
albums, artists and genres, and the tags that describe them.

    library.py   which folders count, and the index built from them
    tags.py      reads a song's tags and cover on the server (mutagen)
    scan.py      reads the tags of songs that have none, in the background
    history.py   plays as the player reports them, listens, counts and totals
    playlists.py favourites, ratings, playlists, M3U in and out
    queues.py    the current play queue and past ones
    mixes.py     playlists made from the history, and similar songs
    smart.py     smart playlists: songs picked by rules
    lyrics.py    lyrics from .lrc files and songs' tags
    year.py      Your year: a year of listening summed up
"""
