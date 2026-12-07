from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from .base import RecommendationResult
from .training import TrainingSnapshot, positive_id, ranked_results, validate_request


class ContentBasedRecommender:
    """Cosine similarity to the mean of distinct positive/onboarding seed vectors."""

    name = "content_based"

    def __init__(self) -> None:
        self._snapshot: TrainingSnapshot | None = None
        self._matrix = None
        self._indices: dict[int, int] = {}
        self._seeds: dict[int, set[int]] = {}

    def fit(
        self, tracks: list[dict], interactions: list[dict], *,
        onboarding_preferences: dict[int, set[int]] | None = None,
    ) -> None:
        snapshot = TrainingSnapshot(tracks, interactions)
        preferences = onboarding_preferences if onboarding_preferences is not None else {}
        if not isinstance(preferences, dict):
            raise ValueError("onboarding_preferences must map internal user ids to sets of track ids")
        seeds = {}
        for uid, tids in preferences.items():
            if not positive_id(uid) or not isinstance(tids, set) or any(
                not positive_id(tid) for tid in tids
            ):
                raise ValueError("onboarding_preferences requires positive ids and sets")
            seeds[uid] = set(tids) & snapshot.tracks.keys()
        for uid, ratings in snapshot.ratings.items():
            seeds.setdefault(uid, set()).update(tid for tid, score in ratings.items() if score >= 4)
        for uid in seeds:
            seeds[uid] -= snapshot.rejected.get(uid, set())
        vectorizer = TfidfVectorizer()
        tokenize = vectorizer.build_analyzer()
        ids = sorted(snapshot.tracks)
        documents = []
        for tid in ids:
            tokens = []
            for field in ("genre", "artist", "tags"):
                text = snapshot.tracks[tid].get(field)
                if text is not None and not isinstance(text, str):
                    raise ValueError(f"{field} must be a string or None")
                # Field prefixes prevent an artist name from matching a genre by accident.
                tokens.extend(f"{field}_{token}" for token in tokenize(text or ""))
            documents.append(" ".join(tokens))
        matrix = vectorizer.fit_transform(documents) if any(documents) else None
        self._snapshot, self._matrix = snapshot, matrix
        self._indices = {tid: index for index, tid in enumerate(ids)}
        self._seeds = seeds

    def recommend(
        self, user_id: int, k: int = 5, exclude_track_ids: set[int] | None = None,
    ) -> list[RecommendationResult]:
        validate_request(user_id, k, exclude_track_ids)
        if self._snapshot is None:
            raise RuntimeError("fit() must be called before recommend()")
        eligible = self._snapshot.eligible(user_id, k, exclude_track_ids)
        if k == 0 or not eligible or self._matrix is None:
            return []
        indices = [
            self._indices[tid] for tid in sorted(self._seeds.get(user_id, set()))
            if self._matrix[self._indices[tid]].nnz
        ]
        if not indices:
            return []
        profile = self._matrix[indices[0]].copy()
        for index in indices[1:]:
            profile += self._matrix[index]
        profile /= len(indices)
        similarities = cosine_similarity(profile, self._matrix).ravel()
        scores = {
            tid: min(1.0, float(similarities[self._indices[tid]]))
            for tid in eligible if similarities[self._indices[tid]] > 0
        }
        return ranked_results(
            scores, k, self.name,
            "TF-IDF genre/artist/tags similarity to distinct training likes and separate onboarding selections.",
        )
