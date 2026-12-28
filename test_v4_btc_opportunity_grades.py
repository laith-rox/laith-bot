from v4_btc_brain import classify_opportunity


def test_strong_opportunity_requires_clear_evidence_and_edge():
    assert classify_opportunity(6, 2) == "STRONG"
    assert classify_opportunity(8, 3) == "STRONG"


def test_good_opportunity_accepts_moderate_evidence():
    assert classify_opportunity(3, 1) == "GOOD"
    assert classify_opportunity(5, 1) == "GOOD"
    assert classify_opportunity(5, 2) == "GOOD"


def test_wait_remains_for_tied_or_thin_evidence():
    assert classify_opportunity(8, 0) == "WAIT"
    assert classify_opportunity(2, 3) == "WAIT"
    assert classify_opportunity(None, 1) == "WAIT"
