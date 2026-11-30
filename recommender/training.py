"""Shared training-only validation, snapshots and request eligibility."""

from .base import RecommendationResult


def positive_id(value: object) -> bool:
    return type(value) is int and value > 0


class TrainingSnapshot:
    def __init__(self, tracks: list[dict], interactions: list[dict]) -> None:
        if not isinstance(tracks, list) or not isinstance(interactions, list):
            raise ValueError("tracks and interactions must be lists of dictionaries")
        self.tracks: dict[int, dict] = {}
        self.available: set[int] = set()
        for track in tracks:
            if not isinstance(track, dict) or not {"id", "is_available"} <= track.keys():
                raise ValueError("each track requires id and is_available")
            track_id, available = track["id"], track["is_available"]
            if not positive_id(track_id) or track_id in self.tracks:
                raise ValueError("track ids must be unique positive integers")
            if type(available) not in (bool, int) or available not in (0, 1):
                raise ValueError("is_available must be a boolean or integer 0/1")
            self.tracks[track_id] = dict(track)
            if available:
                self.available.add(track_id)
        self.ratings: dict[int, dict[int, int]] = {}
        self.rejected: dict[int, set[int]] = {}
        seen = {}
        for row in interactions:
            if not isinstance(row, dict) or not {"user_id", "track_id", "score"} <= row.keys():
                raise ValueError("each interaction requires user_id, track_id and score")
            user_id, track_id = row["user_id"], row["track_id"]
            score, skips = row["score"], row.get("skip_count", 0)
            if not positive_id(user_id) or not positive_id(track_id):
                raise ValueError("user_id and track_id must be positive integers")
            if score is not None and (type(score) is not int or not 1 <= score <= 5):
                raise ValueError("score must be an integer 1–5 or None (unrated)")
            if type(skips) is not int or skips < 0:
                raise ValueError("skip_count must be a nonnegative integer")
            key, value = (user_id, track_id), (score, skips)
            if key in seen and seen[key] != value:
                raise ValueError("conflicting duplicate user/track interaction")
            seen[key] = value
            if track_id not in self.tracks:
                continue
            if score is not None:
                self.ratings.setdefault(user_id, {})[track_id] = score
            if score in (1, 2) or skips >= 2:
                self.rejected.setdefault(user_id, set()).add(track_id)

    def eligible(self, user_id: int, k: int, exclude_track_ids: set[int] | None) -> set[int]:
        validate_request(user_id, k, exclude_track_ids)
        return self.available - self.rejected.get(user_id, set()) - (exclude_track_ids or set())


def validate_request(user_id: int, k: int, exclude_track_ids: set[int] | None) -> None:
    if not positive_id(user_id):
        raise ValueError("user_id must be a positive internal integer id")
    if type(k) is not int or k < 0:
        raise ValueError("k must be a nonnegative integer")
    if exclude_track_ids is not None and (
        not isinstance(exclude_track_ids, set)
        or any(not positive_id(tid) for tid in exclude_track_ids)
    ):
        raise ValueError("exclude_track_ids must be a set of positive integer ids")


def ranked_results(
    scores: dict[int, float], k: int, algorithm: str, explanation: str,
) -> list[RecommendationResult]:
    return [
        RecommendationResult(tid, float(score), algorithm, explanation)
        for tid, score in sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:k]
    ]
