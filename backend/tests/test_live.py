"""Live view trackers in api.py: ball through missed frames, stationary false balls, baskets."""
from nextrun_cv import api
from nextrun_cv.schema import BallObs, FrameState, PlayerObs, RimObs

SHAPE = (720, 960, 3)
PLAYER_H = 120.0  # px
G = 9.8 * PLAYER_H / api._LiveBall.PLAYER_M  # gravity in px/s^2 at this scale
RIM = RimObs((440, 280, 470, 300), 0.9)  # 30 px wide, centre x 455, top y 280


def player(tid, x=100.0):
    return PlayerObs(track_id=tid, bbox=(x, 500, x + 40, 500 + PLAYER_H), conf=0.9)


def frame(i, t, ball=None, extra=(), players=None):
    cands = ([ball] if ball else []) + list(extra)
    return FrameState(i, t, players if players is not None else [player(1)], ball, cands, [RIM])


def flight(t, x0=200.0, y0=400.0, vx=300.0, vy=-500.0):
    return x0 + vx * t, y0 + vy * t + 0.5 * G * t * t


def test_ball_follows_its_flight_through_missed_frames():
    tr = api._LiveBall()
    seen = {0, 1, 2}  # seen in the first three frames, then missed
    for i in range(6):
        t = i / 6
        b = BallObs(flight(t), 6, 0.5) if i in seen else None
        f = frame(i, t, b)
        predicted, _ = tr.update(f, SHAPE, 0.3)
        assert f.ball is not None
        if i not in seen:
            assert predicted
            x, y = flight(t)
            assert abs(f.ball.xy[0] - x) < 15 and abs(f.ball.xy[1] - y) < 15  # on the gravity arc


def test_ball_stays_with_the_holder_while_hidden():
    tr = api._LiveBall()
    p = player(7, x=300)
    hands = (320.0, 548.0)
    tr.update(frame(0, 0.0, BallObs(hands, 6, 0.6), players=[p]), SHAPE, 0.3)
    for i in range(1, 12):  # 1.8 s with no sighting: longer than any coast, but the player still has it
        f = frame(i, i / 6, None, players=[player(7, x=300 + 5 * i)])
        predicted, _ = tr.update(f, SHAPE, 0.3)
        assert predicted and f.ball is not None
        assert abs(f.ball.xy[0] - (320 + 5 * i)) < 1  # moves with the player


def test_a_ball_that_never_moves_is_ignored():
    tr = api._LiveBall()
    lamp = BallObs((800.0, 100.0), 6, 0.45)
    for i in range(20):
        f = frame(i, i / 6, None, extra=[BallObs(lamp.xy, 6, 0.45)])
        tr.update(f, SHAPE, 0.3)
    assert f.ball is None and not f.ball_candidates


def test_basket_through_the_rim():
    mk = api._LiveMakes()
    assert mk.update(0.0, BallObs((452, 250), 6, 0.6), [RIM], "standard") is None  # above the rim
    m = mk.update(0.3, BallObs((456, 320), 6, 0.6), [RIM], "standard")  # under it, near the centre
    assert m and m["made"] and m["points"] == 2


def test_basket_that_drops_into_the_net_unseen():
    mk = api._LiveMakes()
    fall = lambda t: (452 + 10 * t, 262 + 250 * t + 0.5 * G * t * t)  # falling onto the rim centre
    assert mk.update(0.0, BallObs(fall(0), 6, 0.6), [RIM], "standard", arc=fall) is None
    assert mk.update(0.2, None, [RIM], "standard") is None
    assert mk.update(0.6, None, [RIM], "standard")["made"]


def test_rim_out_is_not_a_basket():
    mk = api._LiveMakes()
    fall = lambda t: (452 + 10 * t, 262 + 250 * t + 0.5 * G * t * t)
    mk.update(0.0, BallObs(fall(0), 6, 0.6), [RIM], "standard", arc=fall)
    assert mk.update(0.3, BallObs((520, 240), 6, 0.6), [RIM], "standard") is None  # bounced up and away
    assert mk.update(0.8, None, [RIM], "standard") is None and not mk.makes


def test_live_basket_turns_the_matching_missed_shot_into_a_make():
    mk = api._LiveMakes()
    mk.makes = [{"type": "shot", "t": 10.0, "player": "track:3", "made": True, "three": False, "points": 2}]
    game = {"frames": 1, "fps": 6.0, "players": [], "events": [
        {"type": "shot", "t": 8.5, "player": "track:3", "made": False, "three": False, "points": 0}],
        "totals": {k: 0 for k in ("points", "shots", "makes", "misses", "threes", "rebounds", "assists",
                                  "possessions", "passes", "steals", "turnovers")}}
    game["totals"].update(shots=1, misses=1)
    g = mk.merge(game)
    assert g["totals"]["makes"] == 1 and g["totals"]["misses"] == 0 and g["totals"]["points"] == 2
    assert g["events"][0]["made"] and g["totals"]["shots"] == 1
