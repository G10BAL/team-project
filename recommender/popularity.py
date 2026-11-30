from .base import RecommendationResult
from .training import TrainingSnapshot, validate_request


class PopularityRecommender:
    """Popularity and personal exclusions derived only from a training snapshot."""

    name = "popularity"

    def __init__(self) -> None:
        self._snapshot: TrainingSnapshot | None = None
        self._ranking: list[tuple[int, int]] = []

    def fit(self, tracks: list[dict], interactions: list[dict]) -> None:
        snapshot = TrainingSnapshot(tracks, interactions)
        counts = dict.fromkeys(snapshot.available, 0)
        for ratings in snapshot.ratings.values():
            for track_id, score in ratings.items():
                if track_id in counts and score in (4, 5):
                    counts[track_id] += 1
        ranking = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        self._snapshot, self._ranking = snapshot, ranking

    def recommend(
        self, user_id: int, k: int = 5, exclude_track_ids: set[int] | None = None,
    ) -> list[RecommendationResult]:
        validate_request(user_id, k, exclude_track_ids)
        if self._snapshot is None:
            raise RuntimeError("fit() must be called before recommend()")
        eligible = self._snapshot.eligible(user_id, k, exclude_track_ids)
        results = []
        for track_id, count in self._ranking:
            if len(results) == k:
                break
            if track_id in eligible:
                results.append(RecommendationResult(
                    track_id, float(count), self.name,
                    f"{count} distinct users rated this track 4 or 5 in training data.",
                ))
        return results
