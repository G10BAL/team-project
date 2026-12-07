from math import sqrt

from .base import RecommendationResult
from .training import TrainingSnapshot, ranked_results, validate_request


class CollaborativeRecommender:
    """User kNN: at most five positive centred-cosine neighbours, two common ratings."""

    name = "collaborative"

    def __init__(self) -> None:
        self._snapshot: TrainingSnapshot | None = None

    def fit(self, tracks: list[dict], interactions: list[dict]) -> None:
        self._snapshot = TrainingSnapshot(tracks, interactions)

    def recommend(
        self, user_id: int, k: int = 5, exclude_track_ids: set[int] | None = None,
    ) -> list[RecommendationResult]:
        validate_request(user_id, k, exclude_track_ids)
        if self._snapshot is None:
            raise RuntimeError("fit() must be called before recommend()")
        eligible = self._snapshot.eligible(user_id, k, exclude_track_ids)
        target = self._snapshot.ratings.get(user_id, {})
        if k == 0 or not eligible or len(target) < 2:
            return []
        neighbours = []
        for uid, ratings in self._snapshot.ratings.items():
            if uid == user_id:
                continue
            common = sorted(target.keys() & ratings.keys())
            if len(common) < 2:
                continue
            dot = sum((target[tid] - 3) * (ratings[tid] - 3) for tid in common)
            norm = sqrt(sum((target[tid] - 3) ** 2 for tid in common)) * sqrt(
                sum((ratings[tid] - 3) ** 2 for tid in common)
            )
            if norm and dot > 0:
                neighbours.append((uid, dot / norm))
        neighbours.sort(key=lambda item: (-item[1], item[0]))
        weighted, weights = {}, {}
        for uid, similarity in neighbours[:5]:
            for tid, rating in self._snapshot.ratings[uid].items():
                if tid in eligible:
                    weighted[tid] = weighted.get(tid, 0.0) + similarity * rating
                    weights[tid] = weights.get(tid, 0.0) + similarity
        scores = {
            tid: max(0.0, min(1.0, (total / weights[tid] - 1) / 4))
            for tid, total in weighted.items()
        }
        return ranked_results(
            scores, k, self.name,
            "User-kNN prediction from training ratings normalized from 1–5 to 0–1; "
            "up to 5 positive centred-cosine neighbours with at least 2 co-rated tracks.",
        )
