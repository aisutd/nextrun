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


def test_a_lost_ball_goes_to_the_nearest_player_and_a_real_sighting_wins():
    tr = api._LiveBall()
    tr.update(frame(0, 0.0, BallObs((320.0, 548.0), 6, 0.6), players=[player(7, x=300)]), SHAPE, 0.3)
    others = [player(8, x=340), player(9, x=800)]  # 7 left the picture; 8 is next to where the ball was
    for i in range(1, 15):
        f = frame(i, i / 6, None, players=others)
        predicted, _ = tr.update(f, SHAPE, 0.3)
    assert predicted and f.ball is not None and tr.holder == 8 and tr.guess
    f = frame(15, 2.5, BallObs((815.0, 548.0), 6, 0.4), players=others)  # seen with player 9: believed at once
    _, picked = tr.update(f, SHAPE, 0.3)
    assert picked is not None and tr.holder == 9 and not tr.guess


def test_ball_velocity_in_flight_follows_the_arc():
    tr = api._LiveBall()
    for i in range(3):
        t = i / 6
        tr.update(frame(i, t, BallObs(flight(t), 6, 0.5)), SHAPE, 0.3)
    vx, vy, g = tr.velocity(2 / 6, PLAYER_H)
    assert abs(vx - 300) < 20 and abs(vy - (-500 + G * 2 / 6)) < 30 and abs(g - G) < 1


def test_a_running_player_keeps_their_id():
    ids = api._LiveIds()
    # then 1.25 body heights per frame at 4 frames/s: too far for a plain nearest match, fine from the prediction
    for i, x in enumerate([100, 200, 350, 500, 650, 800]):
        assert ids.assign([(x, 500, x + 40, 620)], [0.9], i, i / 4) == [1]


def test_a_hidden_player_stays_on_screen_where_they_are_heading():
    ids, hold = api._LiveIds(), api._LiveHold()

    def detect(i, boxes):  # detections with live ids, as live_frame does
        ps = [PlayerObs(track_id=-1, bbox=b, conf=0.9) for b in boxes]
        for p, k in zip(ps, ids.assign([p.bbox for p in ps], [0.9] * len(ps), i, i / 4)):
            p.track_id = k
        return frame(i, i / 4, players=ps)

    front = (370, 320, 420, 440)  # someone standing still, tracked all along
    for i in range(3):  # player 1 walks right at 80 px/s towards them...
        x = 300 + 20 * i
        hold.update(detect(i, [(x, 300, x + 40, 420), front]), SHAPE, ids)
    for i in range(3, 11):  # ...and is hidden behind them for 2 s
        f = detect(i, [front])
        held = hold.update(f, SHAPE, ids)
        assert held == [1] and len(f.players) == 2
    assert f.players[1].bbox[0] > 340  # moved on with its last velocity, then stopped
    f = detect(12, [front])
    f.t = 3.1
    assert hold.update(f, SHAPE, ids) == []  # gone after HOLD_S


def test_a_player_missed_in_the_open_is_not_left_as_an_empty_box():
    ids, hold = api._LiveIds(), api._LiveHold()
    f = frame(0, 0.0, players=[PlayerObs(track_id=-1, bbox=(300, 300, 340, 420), conf=0.9)])
    f.players[0].track_id = ids.assign([f.players[0].bbox], [0.9], 0, 0.0)[0]
    hold.update(f, SHAPE, ids)
    assert hold.update(frame(1, 0.8, players=[]), SHAPE, ids) == [1]
    assert hold.update(frame(2, 1.5, players=[]), SHAPE, ids) == []


def test_remembered_players_move_with_the_camera():
    ids = api._LiveIds()
    ids.assign([(300, 300, 340, 420)], [0.9], 0, 0.0)
    ids.shift(-200, 0)  # the phone panned right: everything moved 200 px left in the picture
    assert ids.assign([(100, 300, 140, 420)], [0.9], 1, 0.25) == [1]


def test_a_player_at_the_edge_leaves_quickly():
    ids, hold = api._LiveIds(), api._LiveHold()
    f = frame(0, 0.0, players=[PlayerObs(track_id=-1, bbox=(930, 300, 960, 420), conf=0.9)])
    f.players[0].track_id = ids.assign([f.players[0].bbox], [0.9], 0, 0.0)[0]
    hold.update(f, SHAPE, ids)
    assert hold.update(frame(1, 0.4, players=[]), SHAPE, ids) == [1]
    assert hold.update(frame(2, 1.0, players=[]), SHAPE, ids) == []


def test_a_slow_ball_is_not_sent_falling_along_an_arc():
    tr = api._LiveBall()
    far = [player(1, x=700)]  # nobody near the ball's hands
    for i, xy in enumerate([(298.0, 305.0), (321.0, 321.0), (337.0, 353.0)]):  # drifting ~1 player height / s
        tr.update(frame(i, i / 3, BallObs(xy, 6, 0.5), players=far), SHAPE, 0.3)
    f = frame(3, 1.0, None, players=far)
    tr.update(f, SHAPE, 0.3)
    assert f.ball is not None and abs(f.ball.xy[1] - 353) < 5  # stays where it was last seen
