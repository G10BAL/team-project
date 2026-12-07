from dataclasses import replace

from .base import RecommendationResult
from .collaborative import CollaborativeRecommender
from .content_based import ContentBasedRecommender
from .popularity import PopularityRecommender
from .training import ranked_results, validate_request


class HybridRecommender:
    """Equal-weight normalized CF/content union, with evidence-based fallbacks."""

    name = "hybrid"

    def __init__(self) -> None:
        self._models: tuple[
            ContentBasedRecommender, CollaborativeRecommender, PopularityRecommender
        ] | None = None
        self._catalogue_size = 0

    def fit(
        self, tracks: list[dict], interactions: list[dict], *,
        onboarding_preferences: dict[int, set[int]] | None = None,
    ) -> None:
        content, collaborative, popularity = (
            ContentBasedRecommender(), CollaborativeRecommender(), PopularityRecommender()
        )
        content.fit(tracks, interactions, onboarding_preferences=onboarding_preferences)
        collaborative.fit(tracks, interactions)
        popularity.fit(tracks, interactions)
        self._models = content, collaborative, popularity
        self._catalogue_size = len(tracks)

    def recommend(
        self, user_id: int, k: int = 5, exclude_track_ids: set[int] | None = None,
    ) -> list[RecommendationResult]:
        validate_request(user_id, k, exclude_track_ids)
        if self._models is None:
            raise RuntimeError("fit() must be called before recommend()")
        if k == 0:
            return []
        content, collaborative, popularity = self._models
        # Rank the complete eligible union, not the components' truncated top-k.
        cb = content.recommend(user_id, self._catalogue_size, exclude_track_ids)
        cf = collaborative.recommend(user_id, self._catalogue_size, exclude_track_ids)
        if cb and cf:
            cb_scores = {r.track_id: r.score for r in cb}
            cf_scores = {r.track_id: r.score for r in cf}
            scores = {
                tid: .5 * cf_scores.get(tid, 0.0) + .5 * cb_scores.get(tid, 0.0)
                for tid in cb_scores.keys() | cf_scores.keys()
            }
            return ranked_results(
                scores, k, self.name,
                "Hybrid: 0.5 × normalized training user-kNN + 0.5 × TF-IDF content similarity; "
                "missing candidate evidence contributes zero.",
            )
        if cb:
            results, reason = cb, "no collaborative evidence"
        elif cf:
            results, reason = cf, "no content-based evidence"
        else:
            results = popularity.recommend(user_id, k, exclude_track_ids)
            reason = "no collaborative or content-based evidence"
        return [
            replace(result, explanation=f"Hybrid fallback: {reason}. {result.explanation}")
            for result in results[:k]
        ]
