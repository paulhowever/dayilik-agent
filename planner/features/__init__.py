"""Optional features, loaded by name. A feature package exposes a module-level `feature` object."""

from __future__ import annotations

import importlib
import logging

from planner.features.base import Feature, JobSpec

log = logging.getLogger(__name__)

FEATURE_NAMES = ("praise", "media", "proactive", "links", "mail", "rhythm", "markets", "schedule", "sport", "myitmo",
                 "signup", "group", "homework", "board", "study")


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
