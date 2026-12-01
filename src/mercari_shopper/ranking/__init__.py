"""Qualification, ranking and result judging (design §6). Factories pick by name."""

from __future__ import annotations

from mercari_shopper.config import Settings
from mercari_shopper.ranking.base import Ranker, ResultJudge
from mercari_shopper.ranking.rule_judge import RuleJudge
from mercari_shopper.ranking.weighted import WeightedRanker


def make_ranker(settings: Settings) -> Ranker:
    if settings.ranker == "weighted":
        return WeightedRanker()
    raise ValueError(f"unknown ranker {settings.ranker!r}; available: weighted")


def make_judge(settings: Settings) -> ResultJudge:
    if settings.judge == "rule":
        return RuleJudge(min_qualified=settings.judge_min_qualified)
    raise ValueError(f"unknown judge {settings.judge!r}; available: rule")
