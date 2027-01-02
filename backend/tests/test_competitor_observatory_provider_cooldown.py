"""Real local persistence and concurrent roles; no merchant or application IO."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os

import pytest

from competitor_observatory.provider_cooldown import ProviderCooldown, ProviderCooldownError
from competitor_observatory.provider_limits import observed_rate_limit


def test_full_wait_is_shared_by_new_instances_and_expires_without_replaying_a_run(tmp_path):
    clock = [100.25]
    path = tmp_path / "provider-cooldown.sqlite3"
    first = ProviderCooldown(path, clock=lambda: clock[0])
    first.defer(9999)
    restarted = ProviderCooldown(path, clock=lambda: clock[0])
    assert restarted.remaining() == 10000
    restarted.defer(1)
    assert first.remaining() == 10000
    clock[0] = 10100
    assert restarted.remaining() == first.remaining() == 0


def test_two_roles_cannot_shorten_a_longer_concurrent_wait(tmp_path):
    path = tmp_path / "provider-cooldown.sqlite3"
    def defer(seconds):
        ProviderCooldown(path, clock=lambda: 100.25).defer(seconds)
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(defer, [9999, 60, 3600, 2 ** 64, 120, 60]))
    assert ProviderCooldown(path, clock=lambda: 100.25).remaining() == 2 ** 64 + 1


@pytest.mark.parametrize("seconds,wait", [(None, 3601), (0, 61), (60, 61), (7200, 7201)])
def test_missing_and_valid_directives_have_a_conservative_wait(seconds, wait):
    state = ProviderCooldown(clock=lambda: 100.25)
    state.defer(seconds)
    assert state.remaining() == wait


@pytest.mark.parametrize("seconds", [True, -1, "120", float("nan"), 10 ** 128])
def test_invalid_wait_does_not_become_a_short_retry(seconds):
    state = ProviderCooldown(clock=lambda: 100.25)
    with pytest.raises(ProviderCooldownError, match="worker_provider_cooldown_invalid"):
        state.defer(seconds)


def test_corrupt_state_fails_closed_and_is_not_replaced(tmp_path):
    path = tmp_path / "provider-cooldown.sqlite3"
    original = b"unusable-private-state"
    path.write_bytes(original)
    path.chmod(0o600)
    with pytest.raises(ProviderCooldownError, match="worker_provider_cooldown_invalid"):
        ProviderCooldown(path).remaining()
    assert path.read_bytes() == original


@pytest.mark.parametrize("path", ["provider-cooldown.sqlite3", str(Path(__file__).resolve().parents[2] / "provider-cooldown.sqlite3")])
def test_checkout_and_relative_state_paths_are_refused(path):
    with pytest.raises(ProviderCooldownError):
        ProviderCooldown(path).remaining()
    assert not Path(path).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner/mode proof runs on governed Linux")
def test_shared_permissions_are_refused_before_state_creation(tmp_path):
    tmp_path.chmod(0o755)
    path = tmp_path / "provider-cooldown.sqlite3"
    with pytest.raises(ProviderCooldownError):
        ProviderCooldown(path).remaining()
    assert not path.exists()


def test_longest_typed_wait_is_used_without_provider_text():
    result = {"evidence": {"observation_facts": {"errors": [
        {"kind": "list_http_error", "status": 429, "retry_after_seconds": 9999},
        {"kind": "list_http_error", "status": 429, "retry_after_seconds": 120},
        {"kind": "list_http_error", "status": 503, "retry_after_seconds": 100000},
        {"kind": "list_http_error", "status": True, "retry_after_seconds": 200000},
    ]}}}
    assert observed_rate_limit(result) == (True, 9999)
    assert observed_rate_limit({"evidence": {"observation_facts": {"errors": []}}}) == (False, None)
