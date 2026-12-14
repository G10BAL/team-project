"""Strict, pseudonymized offline CSV input and seeded feedback-only splits.

The caller must supply pseudonymous IDs: numeric validation cannot establish
their provenance. Keep the complete returned catalog for every scenario and
fit models with training interactions only, never held-out scores or skips.
"""

import csv
from pathlib import Path
import random
import re

from .training import positive_id


_HEADER = ["user_id", "track_id", "score", "genre", "artist", "tags"]


def load_dataset(path: Path) -> tuple[list[dict], list[dict]]:
    """Return (tracks, interactions), sorted by ID and (user_id, track_id).

    CSV requires the exact UTF-8 header user_id,track_id,score,genre,artist,tags.
    IDs are canonical positive decimal integers; scores are integers 1..5.
    Metadata cells may be empty but must agree exactly for each track.
    All catalog tracks are available. Duplicate user/track pairs are rejected,
    even when identical. Header-only input is valid; malformed input raises
    ValueError (filesystem errors propagate). No real-ID mapping is performed.
    """
    tracks = {}
    interactions = []
    seen = set()
    try:
        with path.open(encoding="utf-8", newline="") as source:
            reader = csv.reader(source, strict=True)
            if next(reader, None) != _HEADER:
                raise ValueError("dataset requires header " + ",".join(_HEADER))
            for cells in reader:
                line = reader.line_num
                if len(cells) != len(_HEADER):
                    raise ValueError(f"dataset line {line}: expected six fields")
                if any(re.fullmatch(r"[1-9][0-9]*", cell) is None for cell in cells[:2]):
                    raise ValueError(f"dataset line {line}: IDs must be positive decimal integers")
                if cells[2] not in ("1", "2", "3", "4", "5"):
                    raise ValueError(f"dataset line {line}: score must be an integer 1..5")
                if any("\x00" in cell for cell in cells[3:]):
                    raise ValueError(f"dataset line {line}: metadata contains a NUL character")
                user_id, track_id = map(int, cells[:2])
                key = (user_id, track_id)
                if key in seen:
                    raise ValueError(f"dataset line {line}: duplicate user/track pair")
                seen.add(key)
                track = {"id": track_id, "is_available": True,
                         **dict(zip(_HEADER[3:], cells[3:]))}
                if track_id in tracks and tracks[track_id] != track:
                    raise ValueError(f"dataset line {line}: inconsistent track metadata")
                tracks[track_id] = track
                interactions.append({"user_id": user_id, "track_id": track_id,
                                     "score": int(cells[2])})
    except (csv.Error, UnicodeError) as error:
        raise ValueError("dataset must be well-formed UTF-8 CSV") from error
    return [tracks[key] for key in sorted(tracks)], sorted(
        interactions, key=lambda row: (row["user_id"], row["track_id"])
    )


def _holdout_count(size: int) -> int:
    return min(size - 1, max(1, size // 5)) if size > 1 else 0


def split_dataset(
    interactions: list[dict], scenario: str, seed: int,
) -> tuple[list[dict], list[dict]]:
    """Return sorted, disjoint (train, test) copies without changing input/RNG.

    Hold out floor(n/5), at least one and at most n-1 when n >= 2.
    normal: sample each user's tracks, leaving singleton users in train.
    cold_user/cold_item: sample whole unique users/items, respectively.
    Empty input gives ([], []); one distinct entity stays entirely in train.
    Sort IDs before local Random(seed) sampling for input-order independence.
    Sampling never consults scores. Full catalog metadata is not split.
    """
    if scenario not in ("normal", "cold_user", "cold_item"):
        raise ValueError("scenario must be normal, cold_user or cold_item")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if not isinstance(interactions, list):
        raise ValueError("interactions must be a list of dictionaries")
    rows = []
    seen = set()
    for row in interactions:
        if not isinstance(row, dict) or not {"user_id", "track_id", "score"} <= row.keys():
            raise ValueError("each interaction requires user_id, track_id and score")
        if not positive_id(row["user_id"]) or not positive_id(row["track_id"]):
            raise ValueError("user_id and track_id must be positive integers")
        if type(row["score"]) is not int or not 1 <= row["score"] <= 5:
            raise ValueError("score must be an integer 1..5")
        skips = row.get("skip_count", 0)
        if type(skips) is not int or skips < 0:
            raise ValueError("skip_count must be a nonnegative integer")
        key = (row["user_id"], row["track_id"])
        if key in seen:
            raise ValueError("duplicate user/track pair")
        seen.add(key)
        rows.append(dict(row))
    rows.sort(key=lambda row: (row["user_id"], row["track_id"]))
    rng = random.Random(seed)
    held_out = set()
    field = "track_id" if scenario == "cold_item" else "user_id"
    if scenario == "normal":
        by_user = {}
        for index, row in enumerate(rows):
            by_user.setdefault(row["user_id"], []).append(index)
        for indices in by_user.values():
            held_out.update(rng.sample(indices, _holdout_count(len(indices))))
    else:
        entities = sorted({row[field] for row in rows})
        held_out.update(rng.sample(entities, _holdout_count(len(entities))))
    train, test = [], []
    for index, row in enumerate(rows):
        key = index if scenario == "normal" else row[field]
        (test if key in held_out else train).append(row)
    return train, test
