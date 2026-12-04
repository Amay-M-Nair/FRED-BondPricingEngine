"""Shared test settings.

Hypothesis profiles: "default" for everyday runs, "thorough" for a longer search
(`pytest --hypothesis-profile=thorough`).
"""

from hypothesis import HealthCheck, settings

settings.register_profile("default", max_examples=300, deadline=None,
                          suppress_health_check=[HealthCheck.too_slow])
settings.register_profile("thorough", max_examples=5000, deadline=None,
                          suppress_health_check=[HealthCheck.too_slow])
settings.load_profile("default")
