"""Convert the fixed HetRec 2011 Last.fm archive to an artist-level proxy benchmark."""

import argparse
import csv
import hashlib
import random
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile


SHA256 = "6738f48195667ff03caaab4d32ca9a3133d8cc026b7c3cdaf6ce1010e913c59c"


def prepare(listens, assignments, names, users):
    # Keep evaluation users out of the metadata, even on held-out artists.
    counts = defaultdict(Counter)
    for uid, artist, tag in assignments:
        if uid not in users:
            counts[artist][tag] += 1
    aliases = {uid: i for i, uid in enumerate(sorted(users), start=1)}
    for uid, artist, plays in sorted(listens):
        if uid not in users:
            continue
        top = sorted(counts[artist], key=lambda tag: (-counts[artist][tag], tag))[:3]
        genres = "|".join(names[tag].replace("|", " ") for tag in top)
        # Low play counts do not imply dislike; never manufacture 1–2 ratings.
        score = 5 if plays >= 500 else 4 if plays >= 100 else 3
        yield aliases[uid], artist, score, genres, "", ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if hashlib.sha256(args.archive.read_bytes()).hexdigest() != SHA256:
        parser.error("Expected the original hetrec2011-lastfm-2k.zip; SHA-256 mismatch")
    with ZipFile(args.archive) as source:
        def lines(filename):
            return source.read(filename).splitlines()[1:]

        listens = [tuple(map(int, row.split())) for row in lines("user_artists.dat")]
        users = set(random.Random(42).sample(sorted({uid for uid, _, _ in listens}), 150))
        names = {}
        for row in lines("tags.dat"):
            key, text = row.split(b"\t", 1)
            names[int(key)] = text.decode("latin-1").strip()
        assignments = (map(int, row.split()[:3]) for row in lines("user_taggedartists.dat"))
        with args.output.open("x", encoding="utf-8", newline="") as output:
            writer = csv.writer(output, lineterminator="\n")
            writer.writerow(["user_id", "track_id", "score", "genre", "artist", "tags"])
            writer.writerows(prepare(listens, assignments, names, users))


if __name__ == "__main__":
    main()
