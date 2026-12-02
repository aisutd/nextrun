"""NextRun FastAPI backend: upload a game video, run the CV pipeline in the background, then tag players
and read back the box score (PTS / REB / AST first).

  uvicorn nextrun_cv.api:app --reload          # http://localhost:8000/docs

Each game lives in $NEXTRUN_DATA/<game_id>/ (default results/games/) with the pipeline's files plus
status.json, so state survives restarts. Processing runs in-process (BackgroundTasks); swap in a
real queue (Celery / RQ / Cloud Run jobs) once uploads need a GPU worker.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
import pandas as pd
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from nextrun_cv import pipeline
from nextrun_cv.config import REPO_ROOT, Config, CourtSpec, active_weights
from nextrun_cv.court.venues import apply_venue, list_venues, load_venue
from nextrun_cv.stats.boxscore import HEADLINE, team_totals
from nextrun_cv.court.manual import paint_landmarks
from nextrun_cv.events import overrides as ov
from nextrun_cv.stats.cards import build_summary
from nextrun_cv.video import ffmpeg_exe, probe, read_frame

log = logging.getLogger("nextrun.api")
DATA_DIR = Path(os.environ.get("NEXTRUN_DATA", REPO_ROOT / "results" / "games"))
# Speed / accuracy trade-off for uploads (override with env vars):
MAX_SECONDS = float(os.environ.get("NEXTRUN_MAX_SECONDS", 40))  # analyze the first 40 seconds by default
TARGET_FPS = float(os.environ.get("NEXTRUN_TARGET_FPS", 15))  # analyse ~15 frames/s (every 2nd frame of a 30 fps clip)
MAX_IMGSZ = int(os.environ.get("NEXTRUN_MAX_IMGSZ", 1280))  # ball/rim model input long side; 4K frames are shrunk to this
PLAYER_IMGSZ = int(os.environ.get("NEXTRUN_PLAYER_IMGSZ", 1920))  # preserve detail for distant players in wide outdoor footage
COURTS = Literal["highschool", "fiba", "nba", "ncaa"]
SCORING = Literal["standard", "3x3"]  # standard: 2 inside the arc / 3 outside; 3x3: 1 / 2
Status = Literal["queued", "detecting", "calibrating", "analyzing", "rendering", "done", "failed", "cancelled"]

app = FastAPI(title="NextRun", description="Basketball stat tracking from game video")
# the Expo app (web build / dev server) calls this API from another origin
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
_models = None  # integration.NextRun, loaded on first /frames/analyze
_models_lock = threading.Lock()


class GameStatus(BaseModel):
    id: str
    status: Status
    court: str = "highschool"
    venue: str | None = None
    court_calibrated: bool = False
    error: str | None = None
    # live progress for the app: what each model has found so far
    progress: float = 0.0  # 0..1 over the whole job
    frames_done: int = 0
    frames_total: int = 0
    max_players: int = 0  # most players seen in one frame (player pose + tracking model)
    ball_frames: int = 0  # frames where the ball/rim model found a ball
    rim_frames: int = 0  # frames where it found a rim
    court_conf: float | None = None  # court keypoint model confidence once calibrated
    has_video: bool = False  # annotated video is ready (GET /games/{id}/video)
    render_error: str | None = None
    court_method: str | None = None  # keypoints / lines / manual / estimate
    video_version: float = 0.0  # changes whenever the annotated video is rewritten (cache-buster for the app)
    name: str = ""  # original file name


class Tag(BaseModel):
    name: str
    team: str | None = None


# --- storage -----------------------------------------------------------------------------------------
def _dir(game_id: str) -> Path:
    d = DATA_DIR / game_id
    if not d.is_dir() or not (d / "status.json").exists():
        raise HTTPException(404, f"game {game_id} not found")
    return d


def _status(d: Path) -> GameStatus:
    return GameStatus.model_validate_json((d / "status.json").read_text())


class _Cancelled(Exception):
    """The user pressed Stop: the worker unwinds and deletes the game."""


def _cancelled(d: Path) -> bool:
    return (d / "cancel").exists()


def _check_cancel(d: Path) -> None:
    if _cancelled(d):
        raise _Cancelled


def _set_status(d: Path, **kw) -> GameStatus:
    if _cancelled(d):  # a progress write racing a Stop must not flip the game back to running
        kw["status"] = "cancelled"
    s = _status(d).model_copy(update=kw)
    tmp = d / "status.json.tmp"
    tmp.write_text(s.model_dump_json())
    os.replace(tmp, d / "status.json")
    return s


def _records(df: pd.DataFrame) -> list[dict]:
    return df.astype(object).where(df.notna(), None).to_dict("records")


# --- processing --------------------------------------------------------------------------------------
def _preview(d: Path, img: np.ndarray, f) -> None:
    """Latest detection frame (players, ball candidates, rims drawn on it) -> preview.jpg for the app."""
    img = img.copy()
    for p in f.players:
        x1, y1, x2, y2 = map(int, p.bbox)
        cv2.rectangle(img, (x1, y1), (x2, y2), (60, 76, 231), 2)
    for r in f.rims:
        x1, y1, x2, y2 = map(int, r.bbox)
        cv2.rectangle(img, (x1, y1), (x2, y2), (0, 140, 255), 3)
    for b in f.ball_candidates:
        cv2.circle(img, tuple(map(int, b.xy)), max(5, int(b.radius)), (0, 255, 255), 2)
    scale = 640 / max(img.shape[:2])
    if scale < 1:
        img = cv2.resize(img, None, fx=scale, fy=scale)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
    if ok:
        (d / "preview.tmp").write_bytes(jpg.tobytes())
        os.replace(d / "preview.tmp", d / "preview.jpg")


def _ffmpeg() -> str | None:
    """System ffmpeg, else the one bundled with the imageio-ffmpeg package."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None


def _web_video(src: Path, dst: Path) -> Path:
    """OpenCV writes mp4v, which browsers will not play: re-encode to H.264."""
    exe = _ffmpeg()
    if exe is None:
        raise RuntimeError("ffmpeg not found (pip install imageio-ffmpeg)")
    r = subprocess.run([exe, "-y", "-i", str(src), "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dst)], capture_output=True)
    if r.returncode != 0 or not dst.exists():
        raise RuntimeError("video re-encode failed: " + r.stderr.decode(errors="ignore")[-300:])
    return dst


def _finish(d: Path, cfg: Config, video: str, game_id: str) -> None:
    """analyze -> render -> web video -> done (first processing, and again after a court correction)."""
    _check_cancel(d)
    _set_status(d, status="analyzing", progress=0.75)
    analysis, ids, frames = pipeline.analyze(str(d), cfg)
    _check_cancel(d)
    _set_status(d, status="rendering", progress=0.85, has_video=False, render_error=None)
    try:  # the annotated video is the showpiece, but stats stand without it
        (d / "annotated_web.mp4").unlink(missing_ok=True)
        raw = pipeline.render(video, str(d), cfg, analysis, ids, frames)
        if ffmpeg_exe() is None:  # no ffmpeg: the renderer wrote mp4v, which browsers cannot play
            _web_video(raw, d / "annotated_web.mp4")
        _set_status(d, has_video=True, video_version=time.time())
    except Exception as e:  # noqa: BLE001
        log.warning("game %s: render failed: %s", game_id, e)
        _set_status(d, render_error=str(e)[:300])
    _set_status(d, status="done", progress=1.0)


def recalibrate_game(game_id: str, points: list[tuple[float, float]]) -> None:
    """The person tapped the 4 corners of the key: exact court from those + line alignment, then redo events + video."""
    d = DATA_DIR / game_id
    try:
        cfg = Config.load(d / "config.json")
        video = str(d / "video.mp4")
        info = probe(video)
        px = [(x * info.width, y * info.height) for x, y in points]
        frames = pipeline.load_frames(d / "tracks.json.gz")
        rims = frames[0].rims if frames else []
        rim_xy = max(rims, key=lambda r: r.conf).center if rims else None
        pairs = paint_landmarks(px, cfg.court, rim_xy)
        track = pipeline.calibrate(video, str(d), cfg, manual_points=pairs)
        _set_status(d, court_calibrated=True, court_conf=float(track.best().conf), court_method=track.best().method)
        _finish(d, cfg, video, game_id)
    except _Cancelled:
        shutil.rmtree(d, ignore_errors=True)
    except Exception as e:  # noqa: BLE001
        log.exception("game %s: court correction failed", game_id)
        _set_status(d, status="failed", error=f"court correction failed: {e}")


def _best_device() -> str | None:
    """NEXTRUN_DEVICE, else Apple-silicon GPU (mps) when present; None lets ultralytics use CUDA or the CPU."""
    if os.environ.get("NEXTRUN_DEVICE"):
        return os.environ["NEXTRUN_DEVICE"]
    try:
        import torch

        if torch.backends.mps.is_available():
            return "mps"
    except Exception:  # noqa: BLE001
        pass
    return None


def _fast_config(cfg: Config, video: str) -> None:
    try:
        fps = probe(video).fps
    except Exception:  # noqa: BLE001  (unreadable video: the pipeline reports the real error)
        return
    cfg.stride = max(1, round(fps / TARGET_FPS))
    cfg.max_frames = max(1, int(MAX_SECONDS * fps / cfg.stride)) if MAX_SECONDS > 0 else None
    if MAX_SECONDS > 0:
        log.info("analysing the first %.0f s of the video (%d frames at stride %d)", MAX_SECONDS, cfg.max_frames, cfg.stride)
    else:
        log.info("analysing the full video (%d fps sampling, stride %d)", TARGET_FPS, cfg.stride)
    cfg.models.max_imgsz, cfg.models.ball_max_imgsz = PLAYER_IMGSZ, MAX_IMGSZ
    cfg.court_calib_frames = min(cfg.court_calib_frames, 6)
    cfg.models.device = _best_device()


def _auto_orient(video: Path) -> str | None:
    """Turn a sideways phone video upright, in place. A phone records in the orientation it had when recording
    started, so a session started upright and then filmed sideways is stored on its side - and the models find
    almost nothing in it (hoops in 0 of 150 frames of such a clip, all of them once turned). Hoops decide: the
    ball/rim model looks at a few frames as stored and turned each way, and the video is turned only when the stored
    way shows (almost) no hoop and a turned way clearly does. Returns 'cw' / 'ccw' when it turned the video."""
    from ultralytics import YOLO

    cap = cv2.VideoCapture(str(video))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frames = []
    for k in range(8):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * (k + 0.5) / 8))
        ok, img = cap.read()
        if ok:
            frames.append(img)
    cap.release()
    if len(frames) < 4:
        return None
    model = YOLO(active_weights("ball_hoop"))
    rim_cls = next((int(k) for k, v in model.names.items() if str(v).lower() in ("rim", "hoop")), 1)
    turns = {"none": None, "cw": cv2.ROTATE_90_CLOCKWISE, "ccw": cv2.ROTATE_90_COUNTERCLOCKWISE}
    hits = {}
    for name, rot in turns.items():
        hits[name] = 0
        for img in frames:
            im = img if rot is None else cv2.rotate(img, rot)
            r = model.predict(im, conf=0.4, imgsz=960, device=_best_device(), verbose=False)[0]
            hits[name] += int(r.boxes is not None and any(int(c) == rim_cls for c in r.boxes.cls.cpu()))
    best = max(("cw", "ccw"), key=lambda k: hits[k])
    log.info("orientation check %s: hoops in %s of %d frames", video.parent.name, hits, len(frames))
    if hits["none"] > 1 or hits[best] < max(3, hits["none"] + 3):
        return None
    exe = _ffmpeg()
    if exe is None:
        return None
    tmp = video.with_name("upright.mp4")
    r = subprocess.run([exe, "-y", "-i", str(video), "-vf", "transpose=1" if best == "cw" else "transpose=2",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-an", str(tmp)],
                       capture_output=True)
    if r.returncode != 0 or not tmp.exists():
        log.warning("could not turn %s upright: %s", video, r.stderr.decode(errors="ignore")[-200:])
        tmp.unlink(missing_ok=True)
        return None
    tmp.replace(video)
    return best


def process_game(game_id: str) -> None:
    """detect -> calibrate (optional: stats still work without a court, minus 2PT/3PT) -> analyze -> render."""
    d = DATA_DIR / game_id
    cfg = Config.load(d / "config.json")
    video = str(d / "video.mp4")
    try:
        turned = _auto_orient(d / "video.mp4")
        if turned:
            log.info("game %s: video was sideways, turned %s", game_id, turned)
    except Exception:  # noqa: BLE001  (best effort: analyse the video as it is)
        log.exception("orientation check failed")
    _fast_config(cfg, video)
    cfg.save(d / "config.json")
    seen = {"players": 0, "ball": 0, "rim": 0}

    last = {"t": 0.0}

    def on_frame(n: int, total: int, img, f) -> None:
        _check_cancel(d)
        seen["players"] = max(seen["players"], len(f.players))
        seen["ball"] += bool(f.ball_candidates)
        seen["rim"] += bool(f.rims)
        now = time.monotonic()  # the app polls a few times a second: writing status + preview every frame is wasted time
        if now - last["t"] < 0.4 and n + 1 < total:
            return
        last["t"] = now
        _set_status(d, frames_done=n + 1, frames_total=max(total, n + 1), progress=0.6 * (n + 1) / max(total, n + 1),
                    max_players=seen["players"], ball_frames=seen["ball"], rim_frames=seen["rim"])
        _preview(d, img, f)

    try:
        _check_cancel(d)
        _set_status(d, status="detecting")
        try:
            pipeline.detect(video, str(d), cfg, progress=False, on_frame=on_frame)
        except _Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            if cfg.models.device != "mps":
                raise
            log.warning("game %s: Apple GPU failed (%s); retrying on the CPU", game_id, e)
            cfg.models.device = "cpu"
            seen.update(players=0, ball=0, rim=0)
            pipeline.detect(video, str(d), cfg, progress=False, on_frame=on_frame)
        _check_cancel(d)
        _set_status(d, status="calibrating", progress=0.62, max_players=seen["players"], ball_frames=seen["ball"], rim_frames=seen["rim"])
        try:
            track = pipeline.calibrate(video, str(d), cfg, venue=_status(d).venue)
            conf = None
            try:
                conf = float(track.best().conf)
            except Exception:  # noqa: BLE001
                pass
            _set_status(d, court_calibrated=True, court_conf=conf, court_method=track.best().method, court=cfg.court.name)
            cfg.save(d / "config.json")  # the court type the video turned out to show
        except Exception as e:  # noqa: BLE001
            log.warning("game %s: court calibration failed: %s", game_id, e)
        _finish(d, cfg, video, game_id)
    except _Cancelled:
        log.info("game %s: stopped by the user", game_id)
        shutil.rmtree(d, ignore_errors=True)
    except Exception as e:  # noqa: BLE001
        if _cancelled(d):
            shutil.rmtree(d, ignore_errors=True)
            return
        log.exception("game %s failed", game_id)
        _set_status(d, status="failed", error=str(e))


# --- routes ------------------------------------------------------------------------------------------
@app.get("/venues")
def venues() -> list[str]:
    """Saved camera profiles (data/venues/*.json)."""
    return list_venues()


@app.get("/metrics")
def model_metrics() -> dict:
    """Accuracy of every model (precision / recall / F1, mAP@0.5 and @0.5:0.95, IoU rule, false positive / negative
    reductions vs the previous version), from the recorded test-set evaluations in backend/eval/."""
    from nextrun_cv import model_metrics as mm

    try:
        return mm.report()
    except FileNotFoundError as e:
        raise HTTPException(404, f"evaluation results missing: {e.filename}")


@app.get("/metrics/benchmark")
def metrics_benchmark() -> dict:
    """Latest inference-speed measurement on this machine (and whether one is running)."""
    from nextrun_cv import model_metrics as mm

    return mm.benchmark_state()


@app.post("/metrics/benchmark", status_code=202)
def metrics_benchmark_start() -> dict:
    """Time every active model on a real frame on this machine, in the background; poll GET /metrics/benchmark."""
    from nextrun_cv import model_metrics as mm

    return mm.start_benchmark(DATA_DIR, _models_lock)


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.post("/frames/analyze")
def analyze_frame(image: UploadFile = File(...)):
    """One still image through all three models together: court (checked against the rims), players placed
    on the court with 2PT / 3PT zones, who holds the ball, which basket each rim is."""
    global _models
    img = cv2.imdecode(np.frombuffer(image.file.read(), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "not an image")
    with _models_lock:  # one set of models, one request at a time
        if _models is None:
            from nextrun_cv.integration import NextRun

            _models = NextRun()
        return _models.analyze_image(img)


# --- live camera ---------------------------------------------------------------------------------------
# The app streams camera frames one at a time (send the next once the last answer is back). Tracks persist
# between frames so IDs stay stable; the court is calibrated from the live feed and re-tried until it sticks.
LIVE_IMGSZ = int(os.environ.get("NEXTRUN_LIVE_IMGSZ", 960))
LIVE_NEW_PLAYER_CONF = 0.35  # a first-time box this confident is shown at once
LIVE_CALIB_EVERY = 30  # frames between court attempts while uncalibrated
_live = {"nr": None, "frame": 0, "t0": 0.0, "last_calib": -LIVE_CALIB_EVERY, "fps": 0.0, "record": False, "times": []}
# Phones (Expo Go) cannot record video while grabbing frames, so a live session can keep its frames here instead;
# POST /live/save turns them into a video and runs the full upload pipeline on it.
LIVE_DIR = DATA_DIR.parent / "live"


class _LiveIds:
    """Stable player ids for a live feed. Frames arrive only a few times a second, which the video tracker
    (built for every-frame input) handles badly - it drops players until they match twice. Here every
    detection is kept and gets the id of the nearest recent player (distance in body heights), measured from
    where that player is predicted to be now (last position + velocity), so a running player keeps their id."""

    MAX_DIST = 1.2  # body heights a player can move between two live frames
    MAX_AGE_S = 3.0  # seconds a lost id is remembered (hidden behind someone, missed by the detector)
    PREDICT_S = 0.5  # how far ahead a lost player's last velocity is trusted

    def __init__(self) -> None:
        # id -> {"box", "t", "vx", "vy", "hits"}; velocity in px/s of the box centre
        self.tracks: dict[int, dict] = {}
        self.next_id = 1

    def shift(self, dx: float, dy: float) -> None:
        """The camera moved (a hand-held phone): move every remembered player with the picture."""
        if dx or dy:
            for tr in self.tracks.values():
                x1, y1, x2, y2 = tr["box"]
                tr["box"] = (x1 + dx, y1 + dy, x2 + dx, y2 + dy)

    def predicted(self, k: int, t: float) -> tuple[float, float, float, float]:
        tr = self.tracks[k]
        dt = min(max(0.0, t - tr["t"]), self.PREDICT_S)
        x1, y1, x2, y2 = tr["box"]
        return x1 + tr["vx"] * dt, y1 + tr["vy"] * dt, x2 + tr["vx"] * dt, y2 + tr["vy"] * dt

    def velocity(self, k: int) -> tuple[float, float]:
        tr = self.tracks.get(k)
        return (tr["vx"], tr["vy"]) if tr else (0.0, 0.0)

    def hits(self, k: int) -> int:
        tr = self.tracks.get(k)
        return tr["hits"] if tr else 0

    def assign(self, boxes: list[tuple[float, float, float, float]], confs: list[float], idx: int,
               t: float | None = None) -> list[int]:
        t = float(idx) / 4 if t is None else t
        self.tracks = {k: v for k, v in self.tracks.items() if t - v["t"] <= self.MAX_AGE_S}
        pairs = []
        for i, (x1, y1, x2, y2) in enumerate(boxes):
            cx, cy, h = (x1 + x2) / 2, (y1 + y2) / 2, max(1.0, y2 - y1)
            for k, tr in self.tracks.items():
                px1, py1, px2, py2 = self.predicted(k, t)
                th = max(1.0, py2 - py1)
                if not 0.5 < h / th < 2.0:  # a different-size body is a different player (or a far one)
                    continue
                d = ((cx - (px1 + px2) / 2) ** 2 + (cy - (py1 + py2) / 2) ** 2) ** 0.5 / max(h, th)
                # the longer a player has been out of sight, the further they may have gone
                if d < self.MAX_DIST + 0.4 * min(t - tr["t"], 2.0):
                    pairs.append((d, i, k))
        ids: dict[int, int] = {}
        used: set[int] = set()
        for d, i, k in sorted(pairs):
            if i not in ids and k not in used:
                ids[i] = k
                used.add(k)
        out = []
        for i, box in enumerate(boxes):
            if i not in ids:
                ids[i] = self.next_id
                self.next_id += 1
            k = ids[i]
            old = self.tracks.get(k)
            vx = vy = 0.0
            hits = 1
            if old is not None:
                dt = t - old["t"]
                if 0 < dt <= 1.0:
                    ox, oy = (old["box"][0] + old["box"][2]) / 2, (old["box"][1] + old["box"][3]) / 2
                    nx, ny = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                    h = max(1.0, box[3] - box[1])
                    cap = 3.0 * h  # body heights per second: faster is a detection jump, not running
                    ivx, ivy = max(-cap, min(cap, (nx - ox) / dt)), max(-cap, min(cap, (ny - oy) / dt))
                    vx, vy = 0.5 * old["vx"] + 0.5 * ivx, 0.5 * old["vy"] + 0.5 * ivy
                hits = old["hits"] + 1
            self.tracks[k] = {"box": tuple(float(v) for v in box), "t": t, "vx": vx, "vy": vy, "hits": hits}
            out.append(k)
        return out


_live_ids = _LiveIds()


class _LiveBall:
    """Keeps the ball on screen in the live view, every frame it can be placed. The detector misses the ball when it
    is blurred in flight, small, or hidden behind a player, so the live view also uses what it knows about the ball:
    - held: once the ball is seen at a player's hands it stays with that player (between the wrists) for as long as
      the player is in view and the ball is not seen anywhere else - also while the body hides it;
    - in the air: the last sightings since it left a player are fitted with a flight arc (straight across, a
      parabola up and down, as gravity makes it in a fixed camera's image) and the ball follows the arc through
      missed frames for up to AIR_COAST_S;
    - weak detections (down to LIVE_BALL_CONF) are taken when they are where the arc / holder / last position says
      the ball should be; a normal-confidence detection (or a weaker one at someone's hands) starts a new track.
    It also holds hoops for HOLD_RIMS_S when a frame misses them and drops 'hoops' far too big to be one.
    The live stats get the sightings this picks (real detections only, never the predicted positions)."""

    LOOSE_COAST_S = 0.7  # a ball nobody holds and that is not in a clear flight: seconds it stays on screen
    AIR_COAST_S = 1.2  # a ball on a fitted flight arc
    FLIGHT_MIN_SPEED = 1.5  # player heights per second: slower sightings are not followed along an arc
    HOLDER_LOST_S = 0.6  # the holder out of sight this long: the ball is lost too
    START_CONF = 0.25
    START_CONF_AT_HANDS = 0.15
    GATE_HEIGHTS = 0.6  # a weak detection may be this many player heights from the prediction...
    GATE_PER_S = 5.0  # ...plus this many per second since the ball was last seen
    HOLD_RIMS_S = 1.0
    ARC_WINDOW_S = 1.5  # sightings used for the flight fit
    PLAYER_M = 1.75  # typical player height, to turn gravity into pixels
    # something round that never moves (a ball on the sideline, a lamp, a logo) is detected as 'the ball' in frame
    # after frame; the tracker would jump to it whenever the real ball is missed. A spot with a detection in at
    # least STATIC_MIN_FRAMES frames spread over STATIC_SPAN_S, all within STATIC_TOL of the frame width, is ignored.
    STATIC_WINDOW_S = 4.0
    STATIC_SPAN_S = 1.5
    STATIC_MIN_FRAMES = 6
    STATIC_TOL = 0.006
    BALL_MAX_R_H = 0.15  # largest believable ball radius, in player heights (a real one is ~0.07)
    GUESS_MAX_S = 30.0  # after this long without a sighting the ball is no longer shown at all
    LOST_LOOK_S = 2.0  # a lost ball is looked for harder around its last place for this long
    RED_HUE, RED_SAT = 160, 120  # OpenCV hue (0-180): red shorts / pink bibs, not a basketball
    COOL_SAT = 90  # blue / green this saturated is a jersey or the court
    # a sighting outside the gate while the ball is still followed is believed only if this confident, or once the
    # ball has gone unseen for JUMP_AFTER_S: a ball cannot cross the court in a frame, a red shirt can be "seen" there
    JUMP_CONF = 0.85
    JUMP_AFTER_S = 0.6

    def __init__(self) -> None:
        self.track: list[tuple[float, float, float]] = []  # (t, x, y) of real sightings since it left a player
        self.xy: tuple[float, float] | None = None
        self.r = 6.0
        self.conf = 0.0
        self.t_seen = -1e9
        self.holder: int | None = None
        self.t_holder = -1e9
        self.rims: list = []
        self.t_rims = -1e9
        self.seen_spots: list[tuple[float, float, float]] = []  # (t, x, y) of every detection, for the static check
        self.fixed: list[tuple[float, float]] = []  # spots found to be fixed objects (see drop_static)
        self.real = False  # the ball has been seen in play (in someone's hands, or moving); only then is it guessed
        self.guess = False  # the holder is a guess (see guess_holder), not a sighting
        self.last_xy: tuple[float, float] | None = None  # where the ball was last shown
        self.hist: list[tuple[float, float, float]] = []  # (t, x, y) shown lately, for the velocity

    def drop_wrong_color(self, f, img) -> None:
        """Remove 'balls' whose colour no basketball has: strongly saturated red-magenta (red shorts, a pink bib) or
        blue / green (a jersey, the court). A basketball is orange to tan, and in shadow or glare it loses
        saturation rather than turning red or blue, so only clearly coloured spots are judged."""
        H, W = img.shape[:2]
        keep = []
        for b in f.ball_candidates:
            r = max(2, int(0.6 * float(b.radius)))
            x, y = int(b.xy[0]), int(b.xy[1])
            patch = img[max(0, y - r):min(H, y + r + 1), max(0, x - r):min(W, x + r + 1)]
            if patch.size == 0 or b.radius < 4:
                keep.append(b)
                continue
            hh, ss, _ = np.median(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV).reshape(-1, 3), axis=0)
            red = (hh >= self.RED_HUE or hh <= 2) and ss >= self.RED_SAT
            blue_green = 38 <= hh <= 135 and ss >= self.COOL_SAT
            if not (red or blue_green):
                keep.append(b)
        f.ball_candidates = keep
        if f.ball is not None and f.ball not in keep:
            f.ball = max(keep, key=lambda b: b.conf) if keep else None

    def drop_static(self, f, W: int) -> None:
        """Remove detections at spots where a 'ball' has been sitting still (see STATIC_*)."""
        t = f.t
        self.seen_spots = [s for s in self.seen_spots if t - s[0] <= self.STATIC_WINDOW_S]
        tol = self.STATIC_TOL * W
        keep = []
        for b in f.ball_candidates:
            # a spot found to be a fixed object (a lamp, a logo) stays ignored for the whole session
            if any(abs(x - b.xy[0]) <= 2 * tol and abs(y - b.xy[1]) <= 2 * tol for x, y in self.fixed):
                continue
            ts = {s[0] for s in self.seen_spots if abs(s[1] - b.xy[0]) <= tol and abs(s[2] - b.xy[1]) <= tol}
            if len(ts) >= self.STATIC_MIN_FRAMES and max(ts) - min(ts) >= self.STATIC_SPAN_S:
                # a ball resting where nobody is near can be a real ball too, but one that later moves leaves the spot
                if self.holder is None and len(self.fixed) < 50:
                    self.fixed.append((float(b.xy[0]), float(b.xy[1])))
            else:
                keep.append(b)
        self.seen_spots += [(t, *b.xy) for b in f.ball_candidates]
        f.ball_candidates = keep
        if f.ball is not None and all(f.ball is not b for b in keep):
            f.ball = max(keep, key=lambda b: b.conf) if keep else None

    def drop_wrong_size(self, f, ph: float) -> None:
        """A basketball is ~0.14 player heights across. A 'ball' much bigger than that next to these players is a
        head, a shirt or a blob the zoomed look made up; drawn, it is a huge ring over the picture."""
        if not f.players:
            return
        rmax = self.BALL_MAX_R_H * ph + 3
        keep = [b for b in f.ball_candidates if b.radius <= rmax]
        if len(keep) != len(f.ball_candidates):
            f.ball_candidates = keep
            if f.ball is not None and all(f.ball is not b for b in keep):
                f.ball = max(keep, key=lambda b: b.conf) if keep else None

    @staticmethod
    def _hands(p):
        """Where a held ball is: between the wrists if the pose sees them, else chest height."""
        k = p.keypoints
        if k is not None:
            w = [k[i] for i in (9, 10) if k[i][2] >= 0.3]
            if w:
                return float(np.mean([x[0] for x in w])), float(np.mean([x[1] for x in w]))
        x1, y1, x2, y2 = p.bbox
        return (x1 + x2) / 2, y1 + 0.4 * (y2 - y1)

    def _arc(self, t: float, ph: float) -> tuple[float, float] | None:
        """Position at time t on the flight through the recent sightings, or None without two of them. Across the
        picture the ball moves at a steady speed; up and down it falls with gravity, which in pixels is 9.8 m/s^2
        times the pixels per metre (players' height in pixels / PLAYER_M). With gravity known, two sightings give the
        whole arc, so a ball seen only rising still comes down where a real shot would."""
        pts = [p for p in self.track if t - p[0] <= self.ARC_WINDOW_S]
        if len(pts) < 2:
            return None
        ts = np.array([p[0] for p in pts]) - pts[-1][0]
        if ts[-1] - ts[0] < 0.05:
            return None
        xs, ys = np.array([p[1] for p in pts]), np.array([p[2] for p in pts])
        g = 9.8 * ph / self.PLAYER_M
        bx = np.polyfit(ts, xs, 1)
        by = np.polyfit(ts, ys - 0.5 * g * ts ** 2, 1)  # y = y0 + v t + g t^2 / 2
        dt = t - pts[-1][0]
        return float(np.polyval(bx, dt)), float(np.polyval(by, dt) + 0.5 * g * dt ** 2)

    def _flying(self, t: float, ph: float) -> bool:
        """The recent sightings move like a ball in the air (a shot, a pass), fast enough that following an arc makes
        sense. A ball dribbled or carried by someone the detector missed moves slowly; an arc fitted to that just
        drifts off (it once dropped the marker through the floor)."""
        pts = [p for p in self.track if t - p[0] <= self.ARC_WINDOW_S]
        if len(pts) < 2 or pts[-1][0] - pts[0][0] < 0.05:
            return False
        d = ((pts[-1][1] - pts[0][1]) ** 2 + (pts[-1][2] - pts[0][2]) ** 2) ** 0.5
        return d / (pts[-1][0] - pts[0][0]) >= self.FLIGHT_MIN_SPEED * ph

    @staticmethod
    def player_h(f, H: int) -> float:
        heights = [p.bbox[3] - p.bbox[1] for p in f.players]
        return float(np.median(heights)) if heights else 0.2 * H

    def _predict(self, f, t: float, ph: float):
        """(where the ball should be, whether the track is alive, the holder in this frame or None)."""
        holder = next((p for p in f.players if p.track_id == self.holder), None) if self.holder is not None else None
        if holder is not None:
            return self._hands(holder), True, holder
        if self.holder is not None and t - self.t_holder <= self.HOLDER_LOST_S:  # holder briefly out of sight
            return self.xy, self.xy is not None, None
        dt = t - self.t_seen
        arc = self._arc(t, ph) if self._flying(t, ph) else None
        if arc is not None and f.players and arc[1] > max(p.bbox[3] for p in f.players) + 0.5 * ph:
            arc = None  # the arc has gone through the floor: the ball has landed somewhere, it is not flying on
        if arc is not None and dt <= self.AIR_COAST_S:
            return arc, True, None
        if self.xy is not None and dt <= self.LOOSE_COAST_S:
            return self.xy, True, None
        return (arc or self.xy), False, None

    def expect(self, f, shape) -> tuple[tuple[float, float], float, float] | None:
        """Where to look harder for the ball in this frame: (position, search radius, player height) or None."""
        H, _ = shape[:2]
        ph = self.player_h(f, H)
        pred, alive, holder = self._predict(f, f.t, ph)
        if pred is None:
            if self.xy is None or f.t - self.t_seen > self.LOST_LOOK_S:
                return None
            pred = self.xy
        dt = min(max(0.0, f.t - self.t_seen), 1.0)
        radius = ph * (0.9 if holder is not None else self.GATE_HEIGHTS + self.GATE_PER_S * dt * 0.5)
        return pred, radius, ph

    def update(self, f, shape, gain_dist: float):
        """Set f.ball (and fill in missing rims) for the live view. Returns (predicted, picked): predicted is True when
        the ball shown is not a detection; picked is the detection used (or None)."""
        from nextrun_cv.detect.ball_hoop import _plausible_rim
        from nextrun_cv.events.possession import hand_distance
        from nextrun_cv.schema import BallObs

        t = f.t
        H, W = shape[:2]
        self.drop_static(f, W)
        ph = self.player_h(f, H)
        self.drop_wrong_size(f, ph)
        if f.players and f.rims:  # a "hoop" far bigger than a hoop next to these players is a window or a building
            f.rims = [r for r in f.rims if _plausible_rim(r.bbox, ph)]
        if f.rims:
            self.rims, self.t_rims = list(f.rims), t
        elif self.rims and t - self.t_rims <= self.HOLD_RIMS_S:
            f.rims = list(self.rims)

        if self.guess and t - self.t_seen > self.GUESS_MAX_S:
            self.holder, self.guess, self.xy, self.last_xy, self.real = None, False, None, None, False
        pred, alive, holder = self._predict(f, t, ph)
        if holder is not None:
            self.t_holder = t
        elif self.holder is not None and t - self.t_holder > self.HOLDER_LOST_S:
            self.holder = None
        dt = t - self.t_seen
        if not alive and self.guess_holder(f, t, ph, gain_dist):
            pred, alive, holder = self._predict(f, t, ph)
        # an unconfirmed guess (the ball given to the nearest player after it was lost) never blocks a real sighting
        guessing = self.guess and t - self.t_seen > self.LOOSE_COAST_S

        pick = None
        if f.ball_candidates:
            if guessing:
                pick = self._start(f, gain_dist)
            if pick is None and alive and pred is not None:
                gate = ph * (self.GATE_HEIGHTS + self.GATE_PER_S * min(dt, 1.0))
                near = [(b, ((b.xy[0] - pred[0]) ** 2 + (b.xy[1] - pred[1]) ** 2) ** 0.5) for b in f.ball_candidates]
                far_ok = dt >= self.JUMP_AFTER_S
                near = [(b, d) for b, d in near
                        if d <= gate or b.conf >= self.JUMP_CONF or (far_ok and b.conf >= 0.6)]
                if near:
                    # distance counts against a sighting only inside the gate: a confident one outside it can still win
                    pick = max(near, key=lambda bd: bd[0].conf - 0.3 * min(1.0, bd[1] / max(gate, 1.0)))[0]
            if pick is None and not alive:  # mid-track, a weak sighting far from the ball is not taken as a new ball
                pick = self._start(f, gain_dist)

        if pick is not None:
            self.xy, self.r, self.conf, self.t_seen, self.guess = pick.xy, pick.radius, pick.conf, t, False
            f.ball = pick
            near_p = min(f.players, key=lambda p: hand_distance(pick.xy, p), default=None)
            if near_p is not None and hand_distance(pick.xy, near_p) <= gain_dist:
                self.holder, self.t_holder, self.track = near_p.track_id, t, []
                self.real = True  # seen in someone's hands: a real ball in play
            else:
                self.holder = None
                arc = self._arc(t, ph)
                off_arc = arc is not None and ((arc[0] - pick.xy[0]) ** 2 + (arc[1] - pick.xy[1]) ** 2) ** 0.5 > ph
                # a sighting well off the current arc is a new flight (a pass, then the shot): start the fit again
                old = [] if off_arc else [p for p in self.track if t - p[0] <= self.ARC_WINDOW_S]
                self.track = old + [(t, *pick.xy)]
                if len(self.track) >= 2 and abs(self.track[-1][1] - self.track[0][1]) + abs(self.track[-1][2] - self.track[0][2]) > 0.3 * ph:
                    self.real = True  # it moves like a ball in play
            self._shown(t, pick.xy, ph)
            return False, pick
        if not alive or pred is None:
            self.xy, self.holder, self.track, f.ball = None, None, [], None
            return False, None
        # out of the picture to the sides or below; a high shot may leave over the top and come back down
        if not (-0.05 * W <= pred[0] <= 1.05 * W and -1.0 * H <= pred[1] <= 1.05 * H):
            self.xy, self.track, f.ball = None, [], None
            return False, None
        if holder is not None:
            self.xy = pred
        f.ball = BallObs(pred, self.r, self.conf, interpolated=True)
        self._shown(t, pred, ph)
        return True, None

    def _start(self, f, gain_dist: float):
        """A detection good enough to be the ball wherever it is (a new track)."""
        from nextrun_cv.events.possession import hand_distance

        for b in sorted(f.ball_candidates, key=lambda b: -b.conf):
            at_hands = any(hand_distance(b.xy, p) <= gain_dist for p in f.players)
            if b.conf >= self.START_CONF or (at_hands and b.conf >= self.START_CONF_AT_HANDS):
                return b
        return None

    def guess_holder(self, f, t: float, ph: float, gain_dist: float) -> bool:
        """The ball has not been seen for a while (hidden in someone's hands, out of the picture, or the detector keeps
        missing it): rather than show no ball at all, give it to the player nearest to where it was last, who almost
        always has it. Any real sighting replaces the guess. Only for GUESS_MAX_S after the last sighting."""
        from nextrun_cv.events.possession import hand_distance

        last = self.last_xy
        if last is None or not self.real or not f.players or t - self.t_seen > self.GUESS_MAX_S:
            return False
        p = min(f.players, key=lambda p: hand_distance(last, p))
        self.holder, self.t_holder, self.track, self.guess = p.track_id, t, [], True
        self.xy = self._hands(p)
        return True

    def _shown(self, t: float, xy, ph: float) -> None:
        p = (float(xy[0]), float(xy[1]))
        if self.last_xy is not None and ((p[0] - self.last_xy[0]) ** 2 + (p[1] - self.last_xy[1]) ** 2) ** 0.5 > ph:
            self.hist = []  # a jump (a new sighting elsewhere, a pass): no speed from it
        self.last_xy = p
        self.hist = [h for h in self.hist if t - h[0] <= 0.8] + [(t, *p)]

    def velocity(self, t: float, ph: float) -> tuple[float, float, float]:
        """(vx, vy, gravity) of the ball shown, in px/s and px/s^2, so the phone can move the marker on to where the ball
        is by the time the answer is drawn (each answer is about a frame from ~0.3-0.5 s ago). In flight it is the arc's
        own speed and gravity; held, how fast the ball has moved with the player lately (damped: people stop)."""
        if self.holder is None and len(self.track) >= 3 and t - self.t_seen <= 0.5 and self._flying(t, ph):
            a, b = self._arc(t - 0.05, ph), self._arc(t + 0.05, ph)
            if a is not None and b is not None:
                vx, vy = (b[0] - a[0]) / 0.1, (b[1] - a[1]) / 0.1
                if (vx * vx + vy * vy) ** 0.5 <= 8 * ph:  # a real shot or pass, not a bad fit
                    return vx, vy, 9.8 * ph / self.PLAYER_M
        if len(self.hist) >= 2 and self.hist[-1][0] - self.hist[0][0] >= 0.1:
            (t0, x0, y0), (t1, x1, y1) = self.hist[0], self.hist[-1]
            k = 0.5 / (t1 - t0)
            vx, vy = (x1 - x0) * k, (y1 - y0) * k
            sp, cap = (vx * vx + vy * vy) ** 0.5, 1.5 * ph  # people carry the ball at walking/running speed
            if sp > cap:
                vx, vy = vx * cap / sp, vy * cap / sp
            return vx, vy, 0.0
        return 0.0, 0.0, 0.0


class _LiveHold:
    """Players stay on screen as long as they are in the picture: a player the detector skips (blur, someone in
    front of them) is drawn where they are predicted to be for up to HOLD_S, unless a detected box already covers
    that spot. One who was at the edge of the picture has probably walked out, so they go after EDGE_HOLD_S."""

    HOLD_S = 2.5  # hidden behind someone (their box overlaps a detected player)
    OPEN_HOLD_S = 0.9  # missed in the open: they have probably moved, a box left there would be empty
    EDGE_HOLD_S = 0.6
    EDGE = 0.02  # fraction of the frame
    SAME_IOU = 0.6

    def __init__(self) -> None:
        self.last: dict[int, tuple[float, object]] = {}  # track id -> (t, PlayerObs)

    def update(self, f, shape=None, ids: "_LiveIds | None" = None) -> list:
        import copy

        from nextrun_cv.detect.players import _iou as iou

        H, W = (shape[0], shape[1]) if shape is not None else (None, None)

        def at_edge(b) -> bool:
            if H is None:
                return False
            m = self.EDGE
            return b[0] <= m * W or b[2] >= (1 - m) * W or b[1] <= m * H or b[3] >= (1 - m) * H

        def covered(b) -> bool:  # partly behind a detected player
            area = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
            for d in f.players:
                ix = max(0.0, min(b[2], d.bbox[2]) - max(b[0], d.bbox[0]))
                iy = max(0.0, min(b[3], d.bbox[3]) - max(b[1], d.bbox[1]))
                if ix * iy >= 0.15 * area:
                    return True
            return False

        for p in f.players:
            self.last[p.track_id] = (f.t, p)
        seen = {p.track_id for p in f.players}
        held = []
        keep = {}
        for k, (t, p) in self.last.items():
            if k in seen:
                keep[k] = (t, p)
                continue
            q = copy.copy(p)
            if ids is not None and k in ids.tracks:
                q.bbox = ids.predicted(k, f.t)
                q.keypoints = None  # the skeleton was for the old spot
            limit = self.EDGE_HOLD_S if at_edge(q.bbox) else self.HOLD_S if covered(q.bbox) else self.OPEN_HOLD_S
            if f.t - t > limit:
                continue
            keep[k] = (t, p)
            # someone in front only partly covers a hidden player, so a held box is dropped only when a detection
            # sits on nearly the same spot, or when a brand-new id overlaps it (that is this player, re-found)
            if any(iou(q.bbox, d.bbox) > self.SAME_IOU or
                   (iou(q.bbox, d.bbox) > 0.3 and ids is not None and ids.hits(d.track_id) <= 1) for d in f.players):
                continue
            held.append(q)
        self.last = keep
        f.players = f.players + held
        return [q.track_id for q in held]


_live_ball = _LiveBall()
_live_hold = _LiveHold()


class _LiveMakes:
    """Baskets seen directly in the live feed. The live stats rerun the upload pipeline's event pass, which is built
    for 15-30 analysed frames a second and misses baskets at the live rate (~5-7). This watches the tracked ball
    against each hoop instead. A basket is either
    - through: a real sighting above the rim (within ABOVE_REACH_W rim widths of its centre), then, within
      THROUGH_S, a real sighting below the rim plane close to the centre (THROUGH_REACH_W); or
    - into the net: the last sighting is just above the rim near its centre, the ball is falling and its flight arc
      crosses the rim plane within VANISH_REACH_W of the centre, and it is not seen again for VANISH_S (the net
      hides it) - unless it is next seen back above the rim or off to the side (a rim-out).
    The shooter is the last player who held the ball; points follow their zone when the court is known."""

    THROUGH_S = 1.3
    ABOVE_REACH_W = 1.2
    THROUGH_REACH_W = 0.7
    BELOW_MAX_H = 3.0  # a 'through' sighting at most this many rim heights under the rim
    VANISH_S = 0.5
    VANISH_ABOVE_H = 4.0  # last sighting at most this many rim heights above the rim
    VANISH_REACH_W = 0.45
    DEBOUNCE_S = 2.5

    def __init__(self) -> None:
        self.above: dict[int, float] = {}  # rim index -> time the ball was last seen above it
        self.pending: dict | None = None  # a ball that may have dropped into the net: {"t", "rim"}
        self.makes: list[dict] = []
        self.t_last = -1e9
        self.shooter: tuple[int | None, str | None] = (None, None)  # (track id, zone) of the last holder
        self.scoring = "standard"

    def holder(self, track_id: int | None, zone: str | None) -> None:
        if track_id is not None:
            self.shooter = (track_id, zone)

    def _make(self, t: float) -> dict:
        self.t_last = t
        self.above.clear()
        self.pending = None
        pid, zone = self.shooter
        three = zone == "3PT"
        pts = (2 if three else 1) if self.scoring == "3x3" else (3 if three else 2)
        m = {"type": "shot", "t": round(t, 1), "player": None if pid is None else f"track:{pid}", "made": True,
             "three": three, "points": pts, "dunk": False}
        self.makes.append(m)
        return m

    def update(self, t: float, ball, rims, scoring: str, arc=None) -> dict | None:
        """ball: the tracker's real sighting this frame (None when predicted or absent); arc(t) -> (x, y) | None is
        the tracker's flight fit. Returns a new make or None."""
        self.scoring = scoring
        if ball is None:
            p = self.pending
            if p is not None and t - p["t"] >= self.VANISH_S and t - self.t_last > self.DEBOUNCE_S:
                return self._make(p["t"])
            return None
        x, y = ball.xy
        for i, r in enumerate(rims):
            x1, y1, x2, y2 = r.bbox
            w, h, cx = max(x2 - x1, 1.0), max(y2 - y1, 1.0), (x1 + x2) / 2
            if self.pending is not None and self.pending["rim"] == i:
                if y > y1 + 0.3 * h and abs(x - cx) <= self.THROUGH_REACH_W * w and t - self.t_last > self.DEBOUNCE_S:
                    return self._make(self.pending["t"])  # seen again under the rim: it went in
                self.pending = None  # seen back above the rim or off to the side: it came out
            if y < y1 and abs(x - cx) <= self.ABOVE_REACH_W * w:
                self.above[i] = t
                if (arc is not None and y >= y1 - self.VANISH_ABOVE_H * h and abs(x - cx) <= self.ABOVE_REACH_W * w
                        and t - self.t_last > self.DEBOUNCE_S):
                    nxt = arc(t + 0.1)
                    if nxt is not None and nxt[1] > y:  # falling
                        plane = y1 + 0.3 * h
                        for k in range(1, 13):  # where the arc crosses the rim plane, within 0.6 s
                            q = arc(t + 0.05 * k)
                            if q is None:
                                break
                            if q[1] >= plane:
                                if abs(q[0] - cx) <= self.VANISH_REACH_W * w:
                                    self.pending = {"t": t, "rim": i}
                                break
            elif (y > y1 + 0.3 * h and y < y2 + self.BELOW_MAX_H * h and abs(x - cx) <= self.THROUGH_REACH_W * w
                  and i in self.above and 0 < t - self.above[i] <= self.THROUGH_S and t - self.t_last > self.DEBOUNCE_S):
                return self._make(t)
        return None

    def merge(self, game: dict | None) -> dict | None:
        """The live stats with these baskets folded in: a shot the event pass called a miss within a few seconds
        before a basket becomes a make, and a basket with no shot at all is added."""
        if not self.makes:
            return game
        import copy

        g = copy.deepcopy(game) if game else {
            "frames": 0, "fps": 0.0, "players": [], "events": [],
            "totals": {k: 0 for k in ("points", "shots", "makes", "misses", "threes", "rebounds", "assists",
                                      "possessions", "passes", "steals", "turnovers")}}
        T, events = g["totals"], g["events"]
        for m in self.makes:
            shot = next((e for e in events if e["type"] == "shot" and m["t"] - 4.0 <= e["t"] <= m["t"] + 0.5), None)
            if shot is not None and shot.get("made"):
                continue
            if shot is not None:  # the event pass saw the shot but not the ball going in
                outside = 2 if self.scoring == "3x3" else 3
                shot.update(made=True, points=outside if shot.get("three") else m["points"])
                T["misses"] = max(0, T["misses"] - 1)
                player = shot.get("player")
            else:
                events.append(dict(m))
                T["shots"] += 1
                player = m["player"]
            pts = (shot or m)["points"]
            T["makes"] += 1
            T["points"] += pts
            T["threes"] += int(bool((shot or m).get("three")))
            row = next((r for r in g["players"] if r["player"] == player), None)
            if row is None and player is not None:
                row = {"player": player, "track_id": int(player.split(":")[1]) if player.startswith("track:") else None,
                       **{k: 0 for k in STAT_KEYS}}
                g["players"].append(row)
            if row is not None:
                row["PTS"] += pts
                row["FGM"] += 1
                if shot is None:
                    row["FGA"] += 1
        g["events"] = sorted(events, key=lambda e: -e["t"])[:12]
        g["players"].sort(key=lambda r: (-r["PTS"], -r["REB"], -r["AST"], -r["TOUCH"]))
        return g


_live_makes = _LiveMakes()
LIVE_BALL_CONF = float(os.environ.get("NEXTRUN_LIVE_BALL_CONF", 0.1))  # weakest ball detection the live view uses

# Live game events: every live frame is kept, and a background thread re-runs the same offline analysis the
# uploads use (ball tracking, court fusion, possession, shots / makes, rebounds, assists) over the session so
# far, about once a second. Each /live/frame answer carries the latest result.
LIVE_MAX_FRAMES = int(os.environ.get("NEXTRUN_LIVE_MAX_FRAMES", 6000))  # ~15 min at 6-7 frames/s
LIVE_ANALYZE_EVERY = 1.0  # seconds between event passes
_live_buf: list = []  # raw FrameStates (before fusion), in order
_live_events = {"session": 0, "result": None, "busy": False, "last": 0.0}
_live_buf_lock = threading.Lock()

STAT_KEYS = ["PTS", "REB", "AST", "FGM", "FGA", "3PM", "3PA", "OREB", "DREB", "STL", "TOV", "PASS", "TOUCH"]


def _live_analysis(frames: list, calib, cfg: Config) -> dict:
    """The upload pipeline's event pass (minus identity tagging) over the live frames so far."""
    from nextrun_cv import fusion
    from nextrun_cv.detect.ball_track import drop_implausible_rims, track_ball
    from nextrun_cv.events.analyzer import GameAnalyzer
    from nextrun_cv.stats.boxscore import box_score

    if len(frames) < 4:
        return None
    span = frames[-1].t - frames[0].t
    fps = (len(frames) - 1) / span if span > 0 else 6.0
    drop_implausible_rims(frames)
    track_ball(frames, cfg.ball)
    fusion.fuse(frames, calib, cfg)
    analysis = GameAnalyzer(cfg, fps, None, calib).analyze(frames)
    ev = [e for e in analysis.events if e.type != "dribble"]
    shots = [e for e in ev if e.type == "shot"]
    bs = box_score(analysis)
    players = []
    for r in bs.to_dict("records"):
        if not (r["FGA"] or r["REB"] or r["AST"] or r["TOUCH"]):
            continue
        name = str(r["player"])
        players.append({"player": name, "track_id": int(name.split(":")[1]) if name.startswith("track:") else None,
                        **{k: int(r[k]) for k in STAT_KEYS}})
    players.sort(key=lambda r: (-r["PTS"], -r["REB"], -r["AST"], -r["TOUCH"]))

    def feed(e) -> dict:
        d = {"type": e.type, "t": round(float(e.t), 1), "player": e.player}
        if e.type == "shot":
            d.update(made=bool(e.data.get("made")), three=bool(e.data.get("three")),
                     points=int(e.data.get("points", 0)) if e.data.get("made") else 0, dunk=bool(e.data.get("dunk")))
        elif e.type == "rebound":
            d["offensive"] = bool(e.data.get("offensive"))
        elif e.type == "assist":
            d["to"] = e.data.get("scorer") or e.data.get("to")
        return d

    made = [e for e in shots if e.data.get("made")]
    return {
        "frames": len(frames),
        "fps": round(fps, 1),
        "totals": {
            "points": int(sum(e.data.get("points", 2) for e in made)),
            "shots": len(shots),
            "makes": len(made),
            "misses": len(shots) - len(made),
            "threes": sum(1 for e in made if e.data.get("three")),
            "rebounds": sum(1 for e in ev if e.type == "rebound"),
            "assists": sum(1 for e in ev if e.type == "assist"),
            "possessions": sum(1 for e in ev if e.type == "possession_gain"),
            "passes": sum(1 for e in ev if e.type == "pass"),
            "steals": sum(1 for e in ev if e.type == "steal"),
            "turnovers": sum(1 for e in ev if e.type == "turnover"),
        },
        "players": players[:12],
        "events": [feed(e) for e in ev if e.type in ("shot", "rebound", "assist", "steal", "turnover")][-12:][::-1],
    }


def _live_analyze_bg(session: int) -> None:
    import copy

    try:
        with _live_buf_lock:
            frames = copy.deepcopy(_live_buf)
        nr = _live["nr"]
        calib = nr.calib if nr is not None else None
        out = _live_analysis(frames, calib, nr.cfg if nr is not None else Config())
        if session == _live_events["session"] and out is not None:
            _live_events["result"] = out
    except Exception:  # noqa: BLE001  (a failed pass just keeps the previous numbers)
        log.exception("live event analysis failed")
    finally:
        _live_events["busy"] = False


def _live_kick_analysis() -> None:
    now = time.monotonic()
    if _live_events["busy"] or now - _live_events["last"] < LIVE_ANALYZE_EVERY:
        return
    _live_events.update(busy=True, last=now)
    threading.Thread(target=_live_analyze_bg, args=(_live_events["session"],), daemon=True).start()


class _LiveZoom:
    """Far-away players are too small for the pose model at the frame's own size: in a phone shot of a whole half
    court players are ~50 px tall and it finds 2 of 10. Enlarged ~1.8x it finds most of them. So when the players
    are small, the player model looks at the band of the frame they (and the hoops) are in, scaled up, which costs
    less than scaling up the whole frame. Every FULL_EVERY frames it looks at the whole frame to find newcomers."""

    # the players it already finds are the biggest ones (~100 px when the missed ones are ~50 px), so the zoom is a
    # fixed factor whenever those are below SMALL_PX rather than a target size computed from them
    SMALL_PX = 150
    ZOOM = 1.8
    MAX_IMGSZ = 1280  # 1600 finds a few more far players but costs ~170 ms a frame on an M-series GPU
    FULL_EVERY = 6

    def __init__(self) -> None:
        self.recent: list[tuple[float, float, float]] = []  # (top, bottom, median height) of recent frames
        self.n = 0

    def plan(self, shape, rims) -> tuple[int, int, int]:
        """(y1, y2, imgsz) for the player model on this frame."""
        H, W = shape[:2]
        if not self.recent:
            return 0, H, min(1280, max(H, W) // 32 * 32)
        hm = float(np.median([r[2] for r in self.recent]))
        if hm >= self.SMALL_PX:
            return 0, H, min(LIVE_IMGSZ, max(H, W) // 32 * 32)
        zoom = self.ZOOM
        self.n += 1
        if self.n >= self.FULL_EVERY:
            self.n = 0
            return 0, H, int(min(self.MAX_IMGSZ, np.ceil(max(H, W) * 1.4 / 32) * 32))
        rims = [r for r in rims if r[2] - r[0] <= 1.5 * hm and r[3] - r[1] <= 1.5 * hm]  # not a window or a building
        top = min([r[0] for r in self.recent] + [r[1] for r in rims])
        bot = max([r[1] for r in self.recent] + [r[3] for r in rims])
        y1, y2 = int(max(0, top - 1.0 * hm)), int(min(H, bot + 0.5 * hm))
        if y2 - y1 > 0.8 * H:
            return 0, H, int(min(self.MAX_IMGSZ, np.ceil(max(H, W) * 1.4 / 32) * 32))
        return y1, y2, int(min(self.MAX_IMGSZ, np.ceil(max(W, y2 - y1) * zoom / 32) * 32))

    def seen(self, boxes) -> None:
        if boxes:
            hs = [b[3] - b[1] for b in boxes]
            self.recent = (self.recent + [(min(b[1] for b in boxes), max(b[3] for b in boxes), float(np.median(hs)))])[-5:]
        elif self.recent:
            self.recent = self.recent[1:]  # nobody for a while: drift back to the whole frame


_live_zoom = _LiveZoom()


_live_prev_gray: list = [None]


def _live_camera_shift(img: np.ndarray) -> tuple[float, float]:
    """How far the whole picture moved since the last frame (a hand-held phone pans and shakes), in pixels, from
    phase correlation of small grey copies (~2 ms). Small or unsure shifts count as none."""
    scale = 160.0 / max(img.shape[:2])
    g = cv2.cvtColor(cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    g = np.float32(g)
    prev, _live_prev_gray[0] = _live_prev_gray[0], g
    if prev is None or prev.shape != g.shape:
        return 0.0, 0.0
    win = cv2.createHanningWindow(g.shape[::-1], cv2.CV_32F)
    (sx, sy), resp = cv2.phaseCorrelate(prev, g, win)
    if resp < 0.2 or (abs(sx) < 0.5 and abs(sy) < 0.5):
        return 0.0, 0.0
    return sx / scale, sy / scale


def _live_detect(nr, img: np.ndarray, idx: int, t: float):
    """Players (pose model on the frame or a zoomed band of it, plain detection + live ids), then the ball/rim
    detector."""
    from nextrun_cv.detect.players import dedupe_players
    from nextrun_cv.schema import FrameState, PlayerObs

    m = nr.cfg.models
    dx, dy = _live_camera_shift(img)
    _live_ids.shift(dx, dy)
    y1, y2, imgsz = _live_zoom.plan(img.shape, nr.ball_hoop._rims)
    src = img if (y1, y2) == (0, img.shape[0]) else np.ascontiguousarray(img[y1:y2])
    res = nr.players.model.predict(src, classes=[0], conf=m.player_conf, imgsz=imgsz, device=m.device,
                                   iou=m.player_iou, max_det=m.player_max_det, agnostic_nms=True,
                                   half=nr.players._half, verbose=False)[0]
    players = []
    if res.boxes is not None and len(res.boxes):
        xyxy = res.boxes.xyxy.cpu().numpy()
        xyxy[:, [1, 3]] += y1
        confs = res.boxes.conf.cpu().numpy()
        kps = res.keypoints.data.cpu().numpy().copy() if res.keypoints is not None else None
        if kps is not None:
            kps[:, :, 1] += y1
        keep = [i for i in range(len(xyxy)) if xyxy[i][3] - xyxy[i][1] >= m.player_min_height * img.shape[0]]
        players = [PlayerObs(track_id=-1, bbox=tuple(float(v) for v in xyxy[i]), conf=float(confs[i]),
                             keypoints=None if kps is None else kps[i].astype(float)) for i in keep]
        players = dedupe_players(players, m.player_dedupe_iou)
        for p, k in zip(players, _live_ids.assign([p.bbox for p in players], [p.conf for p in players], idx, t)):
            p.track_id = k
    _live_zoom.seen([p.bbox for p in players])
    balls, rims = nr.ball_hoop.detect(img, [p.bbox for p in players])
    ball = max(balls, key=lambda b: b.conf) if balls else None
    return FrameState(idx, t, players, ball, balls, rims)


LIVE_FOCUS_IMGSZ = 640
LIVE_FOCUS_CONF = 0.12


def _live_focus(nr, img: np.ndarray, f) -> int:
    """A second, zoomed look for the ball where the tracker expects it (at the holder's hands, along the flight arc,
    or where it was last seen) when the whole-frame pass found nothing there. A small, blurred or half-hidden ball is
    2-4x bigger in the zoomed crop, which is what the detector needs to see it. Adds the sightings to the frame's
    candidates; returns how many."""
    from nextrun_cv.schema import BallObs

    exp = _live_ball.expect(f, img.shape)
    if exp is None:
        return 0
    (px, py), radius, ph = exp
    if any(((b.xy[0] - px) ** 2 + (b.xy[1] - py) ** 2) ** 0.5 <= radius and b.conf >= 0.3 for b in f.ball_candidates):
        return 0  # already seen there clearly
    H, W = img.shape[:2]
    side = int(np.clip(max(2.2 * radius, 1.6 * ph), 192, 0.7 * min(H, W)))
    cx, cy = int(np.clip(px, side / 2, W - side / 2)), int(np.clip(py, side / 2, H - side / 2))
    x1, y1 = max(0, cx - side // 2), max(0, cy - side // 2)
    crop = np.ascontiguousarray(img[y1:y1 + side, x1:x1 + side])
    if crop.shape[0] < 32 or crop.shape[1] < 32:
        return 0
    det = nr.ball_hoop
    res = det.model.predict(crop, conf=LIVE_FOCUS_CONF, imgsz=LIVE_FOCUS_IMGSZ, device=nr.cfg.models.device,
                            half=det._half, classes=[det.ball_cls], verbose=False)[0]
    added = 0
    if res.boxes is not None and len(res.boxes):
        for b, s in zip(res.boxes.xyxy.cpu().numpy(), res.boxes.conf.cpu().numpy()):
            x, y = float((b[0] + b[2]) / 2 + x1), float((b[1] + b[3]) / 2 + y1)
            r = float(max(b[2] - b[0], b[3] - b[1]) / 2)
            if r > _LiveBall.BALL_MAX_R_H * ph + 3:
                continue  # far too big for a ball next to these players
            same = next((o for o in f.ball_candidates if abs(o.xy[0] - x) <= max(r, 4) and abs(o.xy[1] - y) <= max(r, 4)), None)
            if same is not None:
                same.conf = max(same.conf, float(s))
                continue
            f.ball_candidates.append(BallObs((x, y), r, float(s)))
            added += 1
    if f.ball_candidates:
        f.ball = max(f.ball_candidates, key=lambda b: b.conf)
    return added


def _live_calibrate(nr, img, f, session: int) -> None:
    from nextrun_cv.court.base import CourtNotFound

    try:
        calib = nr.calibrate([img], [f])  # sets nr.calib itself on success
        if session != _live_events["session"]:  # a new live session started meanwhile: its court is unknown
            nr.calib = None
        elif calib is not None:
            nr.calib = calib
    except CourtNotFound:
        pass
    except Exception as e:  # noqa: BLE001  (calibration is best effort while live)
        log.warning("live court calibration failed: %s", e)
    finally:
        _live["calibrating"] = False


def _live_models():
    if _live["nr"] is None:
        from nextrun_cv.integration import NextRun

        cfg = Config()
        cfg.models.device = _best_device()
        cfg.models.max_imgsz = cfg.models.ball_max_imgsz = LIVE_IMGSZ
        _live["stat_ball_conf"] = cfg.models.ball_conf
        cfg.models.ball_conf = min(cfg.models.ball_conf, LIVE_BALL_CONF)  # weak sightings, gated by _LiveBall
        nr = NextRun(cfg)
        # half precision on the Mac GPU: ~37% faster for both live models with the same detections (measured on a
        # phone clip: 7.0 players and 1.43 balls per frame either way). NEXTRUN_LIVE_HALF=0 turns it off.
        if str(cfg.models.device) == "mps" and os.environ.get("NEXTRUN_LIVE_HALF", "1") != "0":
            nr.players._half = nr.ball_hoop._half = True
        _live["nr"] = nr
    return _live["nr"]


@app.post("/live/start")
def live_start(record: bool = False) -> dict:
    """New live session: forget tracks and the court calibration (loads the models on first use).
    `record=true` keeps every frame so the session can be saved as a game afterwards (POST /live/save)."""
    with _models_lock:
        shutil.rmtree(LIVE_DIR, ignore_errors=True)
        if record:
            LIVE_DIR.mkdir(parents=True, exist_ok=True)
        _live_models().reset()
        _live_ids.__init__()
        _live_ball.__init__()
        _live_hold.__init__()
        _live_makes.__init__()
        _live_zoom.__init__()
        _live_prev_gray[0] = None
        with _live_buf_lock:
            _live_buf.clear()
        _live_events.update(session=_live_events["session"] + 1, result=None, last=0.0)
        _live.update(frame=0, t0=time.monotonic(), last_calib=-LIVE_CALIB_EVERY, fps=0.0, record=record, times=[], log=[])
    return {"ok": True, "device": _live["nr"].cfg.models.device or "auto"}


@app.post("/live/frame")
def live_frame(image: UploadFile = File(...)) -> dict:
    """One camera frame through every model: players (tracked, with pose keypoints), ball, rims, court,
    2PT / 3PT zones and who has the ball once the court is known."""
    from nextrun_cv import fusion
    from nextrun_cv.court.base import CourtNotFound

    raw = image.file.read()
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "not an image")
    with _models_lock:
        nr = _live_models()
        start = time.monotonic()
        idx = _live["frame"]
        if _live["record"] and len(_live["times"]) < LIVE_MAX_FRAMES:
            (LIVE_DIR / f"{len(_live['times']):06d}.jpg").write_bytes(raw)
            _live["times"].append(start - _live["t0"])
        f = _live_detect(nr, img, idx, start - _live["t0"])
        if os.environ.get("NEXTRUN_LIVE_FOCUS", "1") != "0":
            _live_focus(nr, img, f)
        import copy

        _live_ball.drop_wrong_color(f, img)
        predicted, picked = _live_ball.update(f, img.shape, nr.cfg.possession.gain_dist)
        # the stats see normal-confidence balls (as in an upload) plus the weak sightings the live tracker vouched for
        kept = copy.deepcopy(f)
        pairs = [(b, orig) for b, orig in zip(kept.ball_candidates, f.ball_candidates)
                 if orig.conf >= _live["stat_ball_conf"] or orig is picked]
        kept.ball_candidates = [b for b, _ in pairs]
        kept.ball = next((b for b, orig in pairs if orig is picked), None) if picked is not None else (
            max(kept.ball_candidates, key=lambda b: b.conf) if kept.ball_candidates else None)
        if kept.ball is not None and picked is not None:
            kept.ball.conf = max(kept.ball.conf, _live["stat_ball_conf"])  # vouched for by the tracker
        with _live_buf_lock:
            _live_buf.append(kept)
            del _live_buf[:-LIVE_MAX_FRAMES]
        held_ids = set(_live_hold.update(f, img.shape, _live_ids))
        if nr.calib is None and idx - _live["last_calib"] >= LIVE_CALIB_EVERY and not _live.get("calibrating"):
            # the court search takes ~2 s: in the background, so the live frames never stop for it
            _live.update(last_calib=idx, calibrating=True)
            threading.Thread(target=_live_calibrate, args=(nr, img, copy.deepcopy(f), _live_events["session"]),
                             daemon=True).start()
        fusion.fuse([f], nr.calib, nr.cfg)
        out = nr.describe(f)
        kps = {p.track_id: p.keypoints for p in f.players if p.keypoints is not None}
        # a weak box seen for the first time is often not a person: show it once it is seen again
        confs = {p.track_id: p.conf for p in f.players}
        out["players"] = [p for p in out["players"]
                          if p["has_ball"] or _live_ids.hits(p["track_id"]) >= 2 or confs.get(p["track_id"], 1.0) >= LIVE_NEW_PLAYER_CONF]
        for p in out["players"]:
            if p["track_id"] in held_ids:
                p["held"] = True
            vx, vy = _live_ids.velocity(p["track_id"])
            p["v"] = [round(vx, 1), round(vy, 1)]  # px/s, so the phone can draw the box where it is now
            k = kps.get(p["track_id"])
            if k is not None:
                p["keypoints"] = [[round(float(x), 1), round(float(y), 1), round(float(c), 2)] for x, y, c in k]
        out["ball_candidates"] = [{"xy": [round(v, 1) for v in b.xy], "r": round(float(b.radius), 1),
                                   "conf": round(float(b.conf), 2)} for b in f.ball_candidates
                                  if b.conf >= _live["stat_ball_conf"] and b is not f.ball]
        if f.ball is not None and out["ball"] is not None:
            out["ball"]["r"] = round(min(float(f.ball.radius), _LiveBall.BALL_MAX_R_H * _LiveBall.player_h(f, img.shape[0]) + 3), 1)
            out["ball"]["conf"] = round(float(f.ball.conf), 2)
            out["ball"]["predicted"] = predicted
            vx, vy, g = _live_ball.velocity(f.t, _live_ball.player_h(f, img.shape[0]))
            out["ball"]["v"] = [round(vx, 1), round(vy, 1)]
            out["ball"]["g"] = round(g, 1)
        holder = next((p for p in out["players"] if p["has_ball"]), None)
        if holder is not None:
            _live_makes.holder(holder["track_id"], holder.get("zone"))
        ph = float(np.median([p.bbox[3] - p.bbox[1] for p in f.players])) if f.players else 0.2 * img.shape[0]
        _live_makes.update(f.t, picked, f.rims, nr.cfg.events.scoring,
                           arc=None if _live_ball.holder is not None else (lambda tt: _live_ball._arc(tt, ph)))
        ms = (time.monotonic() - start) * 1000
        _live["fps"] = 0.8 * _live["fps"] + 0.2 * (1000 / max(ms, 1)) if idx else 1000 / max(ms, 1)
        _live["frame"] = idx + 1
        _live.setdefault("log", []).append((start, ms))  # for the session summary at /live/stop
        out.update(width=img.shape[1], height=img.shape[0], ms=round(ms), model_fps=round(_live["fps"], 1),
                   game=_live_makes.merge(_live_events["result"]))
    _live_kick_analysis()
    return out


@app.post("/games", response_model=GameStatus, status_code=202)
def create_game(
    background: BackgroundTasks,
    video: UploadFile = File(...),
    court: COURTS = Form("highschool"),
    venue: str | None = Form(None),
    scoring: SCORING = Form("standard"),
):
    """Upload a fixed-camera game video. Processing starts in the background; poll GET /games/{id}.
    `venue`: a saved camera profile (GET /venues) - sets the court type and skips court detection."""
    if venue is not None:
        if venue not in list_venues():
            raise HTTPException(404, f"unknown venue {venue!r}")
        court = load_venue(venue)[0].name
    game_id = uuid.uuid4().hex[:12]
    d = DATA_DIR / game_id
    d.mkdir(parents=True)
    webm = (video.filename or "").lower().endswith(".webm") or "webm" in (video.content_type or "")
    raw = d / ("upload.webm" if webm else "video.mp4")
    with open(raw, "wb") as fh:
        while chunk := video.file.read(1 << 20):
            fh.write(chunk)
    if webm:  # live recordings from the browser: no reliable fps/duration in the header, so remux to a 30 fps mp4
        exe = _ffmpeg()
        if exe is None:
            raise HTTPException(500, "ffmpeg not found (pip install imageio-ffmpeg)")
        r = subprocess.run([exe, "-y", "-i", str(raw), "-r", "30", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-an", str(d / "video.mp4")],
                           capture_output=True)
        if r.returncode != 0:
            raise HTTPException(400, "could not read the recording: " + r.stderr.decode(errors="ignore")[-200:])
        raw.unlink(missing_ok=True)
    return _queue_game(d, background, court, venue, scoring, video.filename or "")


def _queue_game(d: Path, background: BackgroundTasks, court: str, venue: str | None, scoring: str, name: str) -> GameStatus:
    """d holds video.mp4: write its config + status and start processing in the background."""
    cfg = Config(court=CourtSpec.preset(court))
    if venue is not None:
        apply_venue(cfg, venue)
    cfg.events.scoring = scoring
    cfg.save(d / "config.json")
    s = GameStatus(id=d.name, status="queued", court=court, venue=venue, name=name)
    (d / "status.json").write_text(s.model_dump_json())
    background.add_task(process_game, d.name)
    return s


@app.post("/live/stop", status_code=204)
def live_stop() -> None:
    """End a live session without saving its frames (the phone recorded its own full-rate video and uploads
    that through POST /games instead)."""
    with _models_lock:
        lg = _live.get("log") or []
        if len(lg) >= 2:
            span = lg[-1][0] - lg[0][0]
            log.warning("live session: %d frames in %.1f s = %.1f frames/s from the phone, server %d ms median",
                        len(lg), span, (len(lg) - 1) / max(span, 1e-3), int(np.median([m for _, m in lg])))
        _live.update(record=False, times=[], log=[])
    shutil.rmtree(LIVE_DIR, ignore_errors=True)


@app.post("/live/save", response_model=GameStatus, status_code=202)
def live_save(background: BackgroundTasks, court: COURTS = Form("highschool"), scoring: SCORING = Form("standard")):
    """End a recorded live session (POST /live/start?record=true): its frames become a video at the rate they
    were captured, which then goes through the same full analysis as an upload. Poll GET /games/{id}."""
    with _models_lock:
        times, _live["record"], _live["times"] = list(_live["times"]), False, []
    frames = sorted(LIVE_DIR.glob("*.jpg"))[: len(times)] if LIVE_DIR.is_dir() else []
    if len(frames) < 8:
        shutil.rmtree(LIVE_DIR, ignore_errors=True)
        raise HTTPException(400, "the live session was too short to save (record for a few seconds)")
    span = times[len(frames) - 1] - times[0]
    fps = min(30.0, max(1.0, (len(frames) - 1) / span)) if span > 0 else 5.0
    first = cv2.imread(str(frames[0]))
    h, w = (first.shape[0] // 2) * 2, (first.shape[1] // 2) * 2
    game_id = uuid.uuid4().hex[:12]
    d = DATA_DIR / game_id
    d.mkdir(parents=True)
    out = cv2.VideoWriter(str(d / "video.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for f in frames:
        img = cv2.imread(str(f))
        if img is None:
            continue
        if img.shape[:2] != (h, w):  # the phone was turned mid-session: fit it to the first frame's size
            img = cv2.resize(img, (w, h))
        out.write(img)
    out.release()
    shutil.rmtree(LIVE_DIR, ignore_errors=True)
    name = f"live-{time.strftime('%Y-%m-%d-%H-%M-%S')}.mp4"
    return _queue_game(d, background, court, None, scoring, name)


@app.get("/games", response_model=list[GameStatus])
def list_games() -> list[GameStatus]:
    """Past uploads, newest first (results are kept on disk, so they survive restarts)."""
    dirs = [p for p in DATA_DIR.glob("*") if (p / "status.json").exists()] if DATA_DIR.is_dir() else []
    dirs.sort(key=lambda p: (p / "status.json").stat().st_mtime, reverse=True)
    return [s for s in (_status(p) for p in dirs[:30]) if s.status != "cancelled"]


@app.get("/games/{game_id}", response_model=GameStatus)
def get_game(game_id: str):
    return _status(_dir(game_id))


@app.post("/games/{game_id}/cancel", status_code=204)
def cancel_game(game_id: str) -> None:
    """Stop an upload that is still processing and throw it away (for when the wrong video was picked).
    The worker notices at the next frame or stage and deletes the folder; a finished game is deleted now."""
    d = _dir(game_id)
    if _status(d).status in ("done", "failed", "cancelled"):
        shutil.rmtree(d, ignore_errors=True)
        return
    (d / "cancel").touch()
    _set_status(d, status="cancelled")


@app.get("/games/{game_id}/preview")
def preview(game_id: str):
    """Latest frame the detection models have processed, with their boxes drawn on it (live while detecting)."""
    p = _dir(game_id) / "preview.jpg"
    if not p.exists():
        raise HTTPException(404, "no preview yet")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/games/{game_id}/video")
def annotated_video(game_id: str):
    """The finished video with every model's output drawn on it (players, ball trail, rims, court, score, minimap)."""
    d = _dir(game_id)
    for name in ("annotated_web.mp4", "annotated.mp4"):
        if (d / name).exists() and _status(d).has_video:
            return FileResponse(d / name, media_type="video/mp4")
    raise HTTPException(409, f"video not ready (status: {_status(d).status})")


class CourtPoints(BaseModel):
    # 4 taps on the painted key, as 0..1 fractions of the frame (x across, y down), going once around it
    points: list[tuple[float, float]]


@app.get("/games/{game_id}/frame")
def first_frame(game_id: str):
    """A still from the video (max 1280 px wide) for tapping court points on."""
    d = _dir(game_id)
    p = d / "first_frame.jpg"
    if not p.exists():
        try:
            img = read_frame(d / "video.mp4", 0)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(409, f"cannot read the video: {e}")
        s_ = 1280 / max(img.shape[:2])
        if s_ < 1:
            img = cv2.resize(img, None, fx=s_, fy=s_, interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(p), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return FileResponse(p, media_type="image/jpeg")


@app.post("/games/{game_id}/court", response_model=GameStatus, status_code=202)
def set_court(game_id: str, body: CourtPoints, bg: BackgroundTasks) -> GameStatus:
    """Tap the 4 corners of the key (baseline corner, other baseline corner, free-throw corner beside it, last corner):
    recalibrates the court exactly, then re-runs events and re-renders the video."""
    d = _dir(game_id)
    if not (d / "tracks.json.gz").exists() or _status(d).status not in ("done", "failed"):
        raise HTTPException(409, "wait until processing has finished")
    if len(body.points) != 4 or any(not (0 <= x <= 1 and 0 <= y <= 1) for x, y in body.points):
        raise HTTPException(422, "send 4 points as fractions of the frame (0..1)")
    s = _set_status(d, status="calibrating", progress=0.62, error=None, has_video=False)
    bg.add_task(recalibrate_game, game_id, body.points)
    return s


@app.get("/games/{game_id}/tagging-frame")
def tagging_frame(game_id: str):
    """Frame with tracker ids drawn on it: use it to fill in PUT /games/{id}/tags."""
    p = _dir(game_id) / "tagging_frame.jpg"
    if not p.exists():
        raise HTTPException(409, "detection has not finished yet")
    return FileResponse(p, media_type="image/jpeg")


def _team_selection_frame(game_id: str, time_s: float):
    """Return the nearest analyzed frame with normalized player boxes for the team picker."""
    d = _dir(game_id)
    tracks = d / "tracks.json.gz"
    if not tracks.exists():
        raise HTTPException(409, "video analysis is not finished yet")
    frames = pipeline.load_frames(tracks)
    if not frames:
        raise HTTPException(409, "no analyzed frames are available")
    # A single sampled frame can miss a player due to blur or occlusion. Pick the clearest frame
    # near the requested time, then union real tracked identities from nearby samples so a brief
    # missed detection doesn't make a player impossible to assign.
    target = max(0.0, time_s)
    nearby = [f for f in frames if abs(f.t - target) <= 2.0]
    frame = max(nearby or frames, key=lambda f: (len(f.players), -abs(f.t - target)))
    info = json.loads((d / "video.json").read_text())
    width, height = int(info["width"]), int(info["height"])
    spans = {}
    for f in frames:
        for p in f.players:
            spans[p.track_id] = spans.get(p.track_id, 0) + 1
    # Use the closest box for each identity within half a second of the displayed image.
    # Track IDs are global, so selecting these still tags the same player for scoring.
    observed = {}
    for candidate in frames:
        if abs(candidate.t - frame.t) > 0.5:
            continue
        for p in candidate.players:
            old = observed.get(p.track_id)
            if old is None or abs(candidate.t - frame.t) < abs(old[0] - frame.t):
                observed[p.track_id] = (candidate.t, p)
    players = [
        {"track_id": p.track_id, "name": f"Player {p.track_id}", "frames_seen": spans.get(p.track_id, 1),
         "bbox": [p.bbox[0] / width, p.bbox[1] / height, p.bbox[2] / width, p.bbox[3] / height]}
        for _, p in observed.values()
    ]
    return d, frame, (width, height), players


@app.get("/games/{game_id}/team-selection")
def team_selection(game_id: str, time_s: float = 0.0):
    d, frame, (width, height), players = _team_selection_frame(game_id, time_s)
    info = json.loads((d / "video.json").read_text())
    duration_s = info["n_frames"] / max(1.0, info["fps"])
    return {"time_s": frame.t, "duration_s": duration_s, "width": width, "height": height,
            "players": players}


@app.get("/games/{game_id}/team-selection/frame")
def team_selection_frame(game_id: str, time_s: float = 0.0):
    d, frame, (width, height), players = _team_selection_frame(game_id, time_s)
    img = read_frame(str(d / "video.mp4"), frame.idx)
    scale = min(1.0, 1600 / max(img.shape[:2]))
    if scale < 1:
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    for player in players:
        x1, y1, x2, y2 = player["bbox"]
        x1, x2 = round(x1 * img.shape[1]), round(x2 * img.shape[1])
        y1, y2 = round(y1 * img.shape[0]), round(y2 * img.shape[0])
        cv2.rectangle(img, (x1, y1), (x2, y2), (0, 220, 255), max(2, round(img.shape[1] / 800)))
        cv2.rectangle(img, (x1, max(0, y1 - 34)), (x1 + 94, y1), (8, 15, 28), -1)
        cv2.putText(img, f"ID {player['track_id']}", (x1 + 5, max(20, y1 - 10)), cv2.FONT_HERSHEY_SIMPLEX,
                    max(0.55, img.shape[1] / 2200), (255, 255, 255), 2, cv2.LINE_AA)
    ok, encoded = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise HTTPException(500, "could not render the selected frame")
    return Response(encoded.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def _team_roster(game_id: str) -> tuple[Path, list[dict]]:
    """Every person tracked anywhere in the analysed video (not just one frame), grouped into identities the same way
    the stats are (lost tracks stitched, re-linked by appearance), with whether they were on the court, the current
    team (a saved choice, else the jersey-colour guess) and the frame with their clearest full-body box."""
    from nextrun_cv import fusion

    d = _dir(game_id)
    if not (d / "tracks.json.gz").exists():
        raise HTTPException(409, "video analysis is not finished yet")
    cfg = Config.load(d / "config.json")
    tags = json.loads((d / "tags.json").read_text()) if (d / "tags.json").exists() else {}
    ids, frames, calib, _fps, _emb, _view, _vc = pipeline.identify(d, cfg)
    min_n = max(5, int(0.02 * len(frames)))  # fewer sightings: a flicker of a detection, not a person (no card)
    if tags:
        # saved picks cover every track of every player shown; a big track they don't name means the tracking was
        # improved since (e.g. a swapped id got split), so the old picks no longer line up: start again from the colour
        # guesses. Flickers never get a card, so they are never saved, and must not throw the picks away.
        seen: dict[int, int] = {}
        for f in frames:
            for p in f.players:
                seen[p.track_id] = seen.get(p.track_id, 0) + 1
        if any(str(t) not in tags for t, n in seen.items() if n >= min_n):
            tags = {}
            ids, frames, calib, _fps, _emb, _view, _vc = pipeline.identify(d, cfg, tags={})
    info = json.loads((d / "video.json").read_text())
    W, H = int(info["width"]), int(info["height"])
    groups: dict[str, dict] = {}
    for f in frames:
        for p in f.players:
            name = ids.player(p.track_id)
            g = groups.setdefault(name, {"tracks": set(), "n": 0, "on": 0, "mapped": 0, "best": None, "first_t": f.t})
            g["tracks"].add(p.track_id)
            g["n"] += 1
            if p.court_xy is not None:
                g["mapped"] += 1
                g["on"] += fusion.on_court(p.court_xy, calib.spec if calib is not None else cfg.court, 0.5, cfg.fusion.play_area)
            # clearest view: a tall, confident box that is not cut off by the frame edge
            x1, y1, x2, y2 = p.bbox
            edge = x1 <= 2 or y1 <= 2 or x2 >= W - 2 or y2 >= H - 2
            score = p.height * p.conf * (0.5 if edge else 1.0)
            if g["best"] is None or score > g["best"][0]:
                g["best"] = (score, f.idx, p.track_id, p.bbox)
    out = []
    for name, g in groups.items():
        if g["n"] < min_n:
            continue  # a flicker of a detection, not a person
        on_court = g["on"] / g["mapped"] >= 0.5 if g["mapped"] >= 5 else None
        tag = next((tags[str(t)] for t in sorted(g["tracks"]) if str(t) in tags), None)
        if tag is not None:
            team, saved = tag.get("team"), True
        else:
            team, saved = (ids.player_team.get(name) if on_court is not False else None), False
        _, fidx, tid, bbox = g["best"]
        out.append({"key": min(g["tracks"]), "name": name, "track_ids": sorted(g["tracks"]), "frames_seen": g["n"],
                    "seen_s": round(g["n"] / max(1e-6, _fps), 1), "first_s": round(g["first_t"], 1),
                    "on_court": on_court, "team": team, "saved": saved,
                    "thumb_frame": fidx, "thumb_bbox": [round(v, 1) for v in bbox]})
    out.sort(key=lambda r: (r["on_court"] is False, -r["frames_seen"]))
    return d, out


@app.get("/games/{game_id}/team-roster")
def team_roster(game_id: str):
    """Players for the team picker: everyone seen in the video, on-court people first."""
    d, players = _team_roster(game_id)
    return {"players": players, "has_court": (d / "court_track.json").exists() or (d / "court.json").exists()}


@app.get("/games/{game_id}/team-roster/thumb")
def team_roster_thumb(game_id: str, frame: int, x1: float, y1: float, x2: float, y2: float):
    """A cut-out of one player (their clearest frame) for the team picker card."""
    d = _dir(game_id)
    cache = d / "thumbs" / f"{frame}_{int(x1)}_{int(y1)}_{int(x2)}_{int(y2)}.jpg"
    if not cache.exists():
        try:
            img = read_frame(str(d / "video.mp4"), int(frame))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(409, f"cannot read the video: {e}")
        h, w = img.shape[:2]
        bw, bh = x2 - x1, y2 - y1
        # a little context around the box, as a 3:4 portrait
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        ch = bh * 1.25
        cw = max(bw * 1.4, ch * 0.75)
        a, b = int(max(0, cx - cw / 2)), int(max(0, cy - ch / 2))
        c, e_ = int(min(w, cx + cw / 2)), int(min(h, cy + ch / 2))
        if c <= a or e_ <= b:
            raise HTTPException(422, "empty crop")
        crop = img[b:e_, a:c]
        s_ = 320 / crop.shape[0]
        crop = cv2.resize(crop, None, fx=s_, fy=s_, interpolation=cv2.INTER_AREA if s_ < 1 else cv2.INTER_CUBIC)
        cache.parent.mkdir(exist_ok=True)
        cv2.imwrite(str(cache), crop, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return FileResponse(cache, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/games/{game_id}/roster")
def get_roster(game_id: str):
    """Tracked people with their current names and auto/manual team guesses for the upload editor."""
    d = _dir(game_id)
    tracks = d / "tracks.json.gz"
    if not tracks.exists():
        raise HTTPException(409, "detection has not finished yet")
    from nextrun_cv.identity.tagging import track_spans

    identities = json.loads((d / "identities.json").read_text()) if (d / "identities.json").exists() else {}
    tags = json.loads((d / "tags.json").read_text()) if (d / "tags.json").exists() else {}
    names = identities.get("track_to_player", {})
    player_teams = identities.get("player_team", {})
    frames = pipeline.load_frames(tracks)
    spans = track_spans(frames)
    players = []
    for track_id, span in sorted(spans.items(), key=lambda item: (item[1].start, item[0])):
        if span.n < 5:
            continue
        tag = tags.get(str(track_id), {})
        name = tag.get("name") or names.get(str(track_id)) or f"Player {track_id}"
        players.append({
            "track_id": track_id,
            "name": name,
            "team": tag.get("team") if "team" in tag else player_teams.get(name),
            "frames_seen": span.n,
            "tagged": bool(tag),
        })
    return {"players": players}


def _render_tagged_game(game_id: str, cfg: Config, analysis, ids, frames) -> None:
    """Refresh the annotated video after team/player tags change, without running any detection models again."""
    d = DATA_DIR / game_id
    video = str(d / "video.mp4")
    try:
        (d / "annotated_web.mp4").unlink(missing_ok=True)
        raw = pipeline.render(video, str(d), cfg, analysis, ids, frames)
        if ffmpeg_exe() is None:
            _web_video(raw, d / "annotated_web.mp4")
        _set_status(d, status="done", progress=1.0, has_video=True, render_error=None, video_version=time.time())
    except Exception as e:  # noqa: BLE001
        log.warning("game %s: render after roster update failed: %s", game_id, e)
        _set_status(d, status="done", progress=1.0, has_video=False, render_error=str(e)[:300])


@app.put("/games/{game_id}/tags")
def set_tags(game_id: str, tags: dict[str, Tag], background: BackgroundTasks):
    """{track_id: {name, team}} -> re-runs analysis (cheap, no re-detection) and returns the new stats."""
    d = _dir(game_id)
    if not (d / "tracks.json.gz").exists():
        raise HTTPException(409, "detection has not finished yet")
    (d / "tags.json").write_text(json.dumps({k: v.model_dump() for k, v in tags.items()}, indent=2))
    cfg = Config.load(d / "config.json")
    analysis, ids, frames = pipeline.analyze(str(d), cfg)
    _set_status(d, status="rendering", progress=0.95, has_video=False, render_error=None)
    background.add_task(_render_tagged_game, game_id, cfg, analysis, ids, frames)
    return get_summary(game_id)


@app.get("/games/{game_id}/stats")
def get_stats(game_id: str):
    """Per-player and per-team box score. `players[*]` leads with PTS / REB / AST."""
    d = _dir(game_id)
    if not (d / "boxscore.csv").exists():
        raise HTTPException(409, f"stats not ready (status: {_status(d).status})")
    bs = pd.read_csv(d / "boxscore.csv")
    return {"headline": HEADLINE, "players": _records(bs), "teams": _records(team_totals(bs))}


@app.get("/games/{game_id}/summary")
def get_summary(game_id: str):
    """Everything the results screen shows: team totals, and a card per player (points, rebounds, assists, rating,
    rank, level, badges, shot log), best first."""
    d = _dir(game_id)
    if not (d / "boxscore.csv").exists():
        raise HTTPException(409, f"stats not ready (status: {_status(d).status})")
    events = json.loads((d / "events.json").read_text()) if (d / "events.json").exists() else []
    out = build_summary(pd.read_csv(d / "boxscore.csv"), events, Config.load(d / "config.json").events.scoring)
    out["charts"] = [n for n in ("shot_chart", "pass_network", "possession") if (d / f"{n}.png").exists()]
    return out



# --- scoring corrections -----------------------------------------------------------------------------------
class ShotFix(BaseModel):
    made: bool | None = None  # True = count it, False = not a basket
    points: int | None = Field(None, ge=1, le=3)
    player: str | None = None  # who to credit (a name from the box score)


class BasketAdd(BaseModel):
    t: float = Field(ge=0)  # seconds into the video
    player: str
    points: int | None = Field(None, ge=1, le=3)


class ScoringMode(BaseModel):
    mode: SCORING


def _reanalyze(game_id: str) -> dict:
    """Corrections change events only: redo the (cheap) analysis, not the detection or the annotated video."""
    d = _dir(game_id)
    if not (d / "tracks.json.gz").exists() or _status(d).status not in ("done", "failed"):
        raise HTTPException(409, "wait until processing has finished")
    pipeline.analyze(str(d), Config.load(d / "config.json"))
    return get_summary(game_id)


@app.post("/games/{game_id}/shots/{frame}")
def fix_shot(game_id: str, frame: int, body: ShotFix):
    """Correct one shot the AI logged: count a missed basket (made=true), remove a wrong one (made=false), change the
    points, or credit another player. `frame` is the shot's `frame` in the summary's scoring log."""
    d = _dir(game_id)
    items = ov.load_overrides(d / "overrides.json")
    prev = next((o for o in items if o.get("type") == "shot" and o.get("frame") == frame), {})
    new = {**prev, "type": "shot", "frame": frame, **body.model_dump(exclude_none=True)}
    ov.save_overrides(d / "overrides.json", ov.upsert(items, new))
    return _reanalyze(game_id)


@app.post("/games/{game_id}/baskets")
def add_basket(game_id: str, body: BasketAdd):
    """A basket the AI never saw at all: credit `player` with it at time `t`."""
    d = _dir(game_id)
    fps = json.loads((d / "video.json").read_text())["fps"] if (d / "video.json").exists() else 30.0
    frame = int(round(body.t * fps))
    new = {"type": "add", "frame": frame, "t": body.t, "player": body.player,
           **({"points": body.points} if body.points else {})}
    ov.save_overrides(d / "overrides.json", ov.upsert(ov.load_overrides(d / "overrides.json"), new))
    return _reanalyze(game_id)


@app.delete("/games/{game_id}/corrections/{kind}/{frame}")
def undo_correction(game_id: str, kind: Literal["shot", "add"], frame: int):
    """Undo a correction (kind 'shot' = a fixed shot, 'add' = a basket you added)."""
    d = _dir(game_id)
    ov.save_overrides(d / "overrides.json", ov.remove(ov.load_overrides(d / "overrides.json"), kind, frame))
    return _reanalyze(game_id)


@app.put("/games/{game_id}/scoring")
def set_scoring(game_id: str, body: ScoringMode):
    """Switch between standard (2 / 3) and 3x3 (1 / 2) scoring and recount."""
    d = _dir(game_id)
    cfg = Config.load(d / "config.json")
    cfg.events.scoring = body.mode
    cfg.save(d / "config.json")
    return _reanalyze(game_id)

@app.get("/games/{game_id}/chart/{name}")
def chart(game_id: str, name: str):
    if name not in ("shot_chart", "pass_network", "possession"):
        raise HTTPException(404, "unknown chart")
    p = _dir(game_id) / f"{name}.png"
    if not p.exists():
        raise HTTPException(404, "chart not available for this game")
    return FileResponse(p, media_type="image/png")


@app.get("/leaderboard")
def leaderboard():
    """Players you have named (tagged) summed over all processed games, best rating first."""
    rows: dict[str, dict] = {}
    for p in DATA_DIR.glob("*/boxscore.csv") if DATA_DIR.is_dir() else []:
        for r in build_summary(pd.read_csv(p), [])["players"]:
            if r["player"].startswith("Player ") or r["player"].startswith("track:"):
                continue  # default names are per game; only named players carry over
            agg = rows.setdefault(r["player"], {"player": r["player"], "games": 0, "PTS": 0, "REB": 0, "AST": 0, "RATING": 0.0})
            agg["games"] += 1
            for k in ("PTS", "REB", "AST", "RATING"):
                agg[k] += r[k]
    return sorted(rows.values(), key=lambda r: -r["RATING"])


@app.get("/games/{game_id}/events")
def get_events(game_id: str, include_dribbles: bool = False):
    """Timestamped event log (shots, rebounds, assists, passes, steals, turnovers...)."""
    p = _dir(game_id) / "events.json"
    if not p.exists():
        raise HTTPException(409, "events not ready")
    events = json.loads(p.read_text())
    return [e for e in events if include_dribbles or e["type"] != "dribble"]
