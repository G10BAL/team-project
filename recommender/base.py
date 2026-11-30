from dataclasses import dataclass


@dataclass(frozen=True)
class RecommendationResult:
    track_id: int
    score: float
    algorithm_used: str
    explanation: str
