"""El limitador de la API: espaciado real incluso cuando solapamos subagentes."""

from __future__ import annotations

import threading

from core.llm.api_client import _Throttle


def test_the_first_call_has_no_wait_and_the_second_is_spaced():
    throttle = _Throttle(min_interval=0.05)
    throttle.mark()

    delay = throttle.wait()

    assert delay > 0
    assert delay <= 0.06


def test_without_a_min_interval_there_is_no_reservation():
    throttle = _Throttle(min_interval=0.0)

    assert throttle.wait(10) == 0.0
    throttle.mark()
    assert throttle.wait(10) == 0.0


def test_overlapping_callers_get_their_own_slot():
    """Dos hilos a la vez: cada uno reserva su ranura, separadas por el intervalo."""
    throttle = _Throttle(min_interval=0.4)
    throttle.mark()
    delays: list = []
    lock = threading.Lock()

    def caller():
        value = throttle.wait()
        with lock:
            delays.append(value)

    threads = [threading.Thread(target=caller) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert len(delays) == 2
    assert all(value > 0 for value in delays)
    assert 0.3 <= abs(delays[0] - delays[1]) <= 0.5


def test_the_token_budget_waits_for_the_window_to_free(monkeypatch):
    """El retraso se calcula y se reserva; aquí solo se finge el sueño."""
    slept: list = []
    from core.llm import api_client

    monkeypatch.setattr(api_client.time, "sleep", lambda seconds: slept.append(seconds))
    throttle = _Throttle(min_interval=0.0, max_tokens_per_minute=100)
    throttle.record(90)

    delay = throttle.wait(50)

    assert delay > 0
    assert slept and slept[0] == min(delay, _Throttle.WINDOW_SECONDS + 1.0)
    # el hueco reservado se convierte en el ancla del siguiente cálculo
    assert throttle.wait(50) > 0


def test_a_request_bigger_than_the_budget_is_not_blocked_forever(monkeypatch):
    slept: list = []
    from core.llm import api_client

    monkeypatch.setattr(api_client.time, "sleep", lambda seconds: slept.append(seconds))
    throttle = _Throttle(min_interval=0.0, max_tokens_per_minute=100)

    assert throttle.wait(500) == 0.0
    assert slept == []


def test_mark_never_moves_a_reserved_slot_backwards():
    throttle = _Throttle(min_interval=1.0)
    throttle.wait()

    reserved = throttle._last_start
    throttle.mark()

    assert throttle._last_start >= reserved
