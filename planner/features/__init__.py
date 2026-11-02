"""Optional features, loaded by name. A feature package exposes a module-level `feature` object."""

from __future__ import annotations

import importlib
import logging

from planner.features.base import Feature, JobSpec
from planner.packs import FEATURE_ORDER

log = logging.getLogger(__name__)

# Every feature, in the loader's order (planner/packs: which of them an instance has). The order of routers and
# pre_intake is Feature.priority, not this list.
FEATURE_NAMES = FEATURE_ORDER


def load_features(names: tuple[str, ...] = FEATURE_NAMES) -> list[Feature]:
    features: list[Feature] = []
    for name in names:
        try:
            module = importlib.import_module(f"planner.features.{name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"planner.features.{name}":
                log.info("feature %s is not installed", name)
                continue
            raise
        features.append(module.feature)
    return features


__all__ = ["Feature", "JobSpec", "load_features"]
