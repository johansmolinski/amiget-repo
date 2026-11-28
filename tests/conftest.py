# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
VECTORS = REPO_ROOT / "specs" / "vectors"


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def vectors() -> Path:
    return VECTORS


def have_lha() -> bool:
    return shutil.which("lha") is not None
