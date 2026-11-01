"""A8: one temp COG_HOME per session, created by the same code as `cog init`.

The whole suite must pass with COG_LLM_BASE_URL unset. No network, ever:
FakeLLM is installed for the session and no test may construct a real client.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict, deque

import numpy as np
import pytest
from pydantic import BaseModel

from cog.llm import install_fake
from cog.store import init_home


class FakeLLM:
    """Queues of canned responses keyed by agent name; deterministic embeddings (§19)."""

    embed_model = "fake-embed"

    def __init__(self) -> None:
        self.queues: dict[str, deque] = defaultdict(deque)
        self.calls: list[dict] = []

    def queue(self, agent: str, *responses) -> None:
        self.queues[agent].extend(responses)

    def reset(self) -> None:
        self.queues.clear()
        self.calls.clear()

    def chat_json(self, system, user, schema, agent=None):
        self.calls.append({"agent": agent, "system": system, "user": user, "schema": schema})
        queue = self.queues[agent]
        if not queue:
            raise AssertionError(f"FakeLLM: no canned response queued for agent={agent!r}")
        item = queue.popleft()
        if isinstance(item, BaseModel):
            return item, {"calls": 1}
        if isinstance(item, str):
            item = json.loads(item)
        return schema.model_validate(item), {"calls": 1}

    def embed(self, texts):
        return [_fake_vector(text) for text in texts]


def _fake_vector(text: str) -> list[float]:
    seed = int(hashlib.sha256(text.encode()).hexdigest(), 16) % (2**32)
    rng = np.random.default_rng(seed)
    vec = rng.normal(size=64)
    return (vec / np.linalg.norm(vec)).tolist()


@pytest.fixture(scope="session", autouse=True)
def fake_llm():
    fake = FakeLLM()
    install_fake(fake)
    os.environ.setdefault("COG_LLM_MODEL", "fake-model")
    os.environ.setdefault("COG_EMBED_MODEL", "fake-embed")
    # FakeLLM queues are per agent; a single worker keeps consumption order deterministic.
    os.environ.setdefault("COG_LLM_CONCURRENCY", "1")
    return fake


@pytest.fixture(autouse=True)
def _reset_fake(fake_llm):
    fake_llm.reset()
    yield


@pytest.fixture(scope="session", autouse=True)
def cog_home(tmp_path_factory):
    home = tmp_path_factory.mktemp("coghome")
    previous = os.environ.get("COG_HOME")
    os.environ["COG_HOME"] = str(home)
    init_home(home)
    yield home
    if previous is None:
        os.environ.pop("COG_HOME", None)
    else:
        os.environ["COG_HOME"] = previous


@pytest.fixture()
def fresh_home(tmp_path, monkeypatch):
    """An initialized, isolated data home; config points at it for the test."""
    home = tmp_path / "home"
    init_home(home)
    monkeypatch.setenv("COG_HOME", str(home))
    return home
