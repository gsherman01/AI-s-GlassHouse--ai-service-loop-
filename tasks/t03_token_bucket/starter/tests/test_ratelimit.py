from ratelimit import TokenBucket


def test_starts_full_and_spends():
    clock = lambda: 0.0
    bucket = TokenBucket(3, 1, clock=clock)
    assert bucket.allow() and bucket.allow() and bucket.allow()
    assert not bucket.allow()
