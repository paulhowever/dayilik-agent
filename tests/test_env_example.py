"""Every Settings field is documented in .env.example, and the example matches the code defaults for model names."""

from pathlib import Path

from planner.config import Settings

EXAMPLE = Path(__file__).resolve().parents[1] / ".env.example"


def example_values() -> dict[str, str]:
    values = {}
    for line in EXAMPLE.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def test_every_setting_is_in_env_example():
    keys = {k.upper() for k in Settings.model_fields}
    assert not keys - set(example_values()), "missing in .env.example"


def test_model_names_match_the_code():
    example, settings = example_values(), Settings(_env_file=None)
    for key in ("GIGACHAT_MODEL", "GIGACHAT_REVIEW_MODEL", "GIGACHAT_FALLBACK_MODELS", "GIGACHAT_SCOPE"):
        assert example[key] == getattr(settings, key.lower())
