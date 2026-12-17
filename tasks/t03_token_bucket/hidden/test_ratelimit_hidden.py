import pytest
from ratelimit import TokenBucket


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_refill_over_time():
    clk = FakeClock(); b = TokenBucket(2, 1, clock=clk)
    assert b.allow(2) and not b.allow()
    clk.t = 1.5
    assert b.available() == pytest.approx(1.5)
    assert b.allow() and not b.allow()


def test_capped_at_capacity():
    clk = FakeClock(); b = TokenBucket(2, 10, clock=clk)
    clk.t = 100
    assert b.available() == pytest.approx(2)


def test_failed_allow_spends_nothing():
    clk = FakeClock(); b = TokenBucket(3, 0, clock=clk)
    b.allow(2)
    assert not b.allow(2)
    assert b.available() == pytest.approx(1)


def test_fractional_cost():
    clk = FakeClock(); b = TokenBucket(1, 0, clock=clk)
    assert b.allow(0.25) and b.available() == pytest.approx(0.75)


@pytest.mark.parametrize("cap,rate", [(0, 1), (-1, 1), (1, -1)])
def test_bad_construction(cap, rate):
    with pytest.raises(ValueError):
        TokenBucket(cap, rate, clock=FakeClock())


@pytest.mark.parametrize("cost", [0, -1, 5])
def test_bad_cost(cost):
    b = TokenBucket(2, 1, clock=FakeClock())
    with pytest.raises(ValueError):
        b.allow(cost)
