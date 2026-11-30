import React, { useEffect, useRef, useState } from "react";
import { Platform, Pressable, StyleSheet, Text, View } from "react-native";
import { CameraView, useCameraPermissions } from "expo-camera";
import { manipulateAsync, SaveFormat } from "expo-image-manipulator";
import Svg, { Circle, G, Line, Rect, Text as SvgText } from "react-native-svg";
import { GameStatus, LiveEvent, liveFrame, LiveFrame, liveSave, liveStart, liveStop, uploadGame } from "../lib/api";
import { BONES, DetectChips, LiveStats, who, ZONE_COLOR } from "./LiveShared";

// Phone (iOS / Android, works in Expo Go): the back camera, grabbed frame by frame and sent through every backend
// model (players + pose, ball, rims, court, 2PT/3PT zones, ball holder), drawn live on top of the preview.
//
// Speed: frames come from a 720p camera session (not 12 MP photos), are sent without re-encoding when they are
// small enough, and two frames are in flight at once so the phone grabs the next frame while the computer runs
// the models on the last one. The boxes glide between answers instead of jumping.
//
// Saving: on iPhone the camera also records the real 30 fps video while it grabs frames; when `active` turns off
// that video is uploaded for the full analysis. Android (Expo Go cannot record and grab frames together) and any
// iPhone where recording fails fall back to the backend's copy of the frames (POST /live/save).
const SEND_LONG_SIDE = 1280; // the backend scales frames to its model size itself
const MIN_LONG_SIDE = 960; // smallest camera picture size worth sending
const IN_FLIGHT = 2;
const RECORD_VIDEO = Platform.OS === "ios";

type Props = {
  active: boolean;
  accent: string;
  onRecorded: (file: File) => void; // web only
  onSaved?: (game: GameStatus) => void;
  onSaveError?: (message: string) => void;
};

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// Smallest "WxH" picture size whose long side is at least MIN_LONG_SIDE (presets like "Photo" are skipped).
function pickSize(sizes: string[]): string | undefined {
  const parsed = sizes
    .map((s) => ({ s, m: /^(\d+)x(\d+)$/.exec(s) }))
    .filter((x) => x.m)
    .map(({ s, m }) => ({ s, long: Math.max(+m![1], +m![2]) }))
    .sort((a, b) => a.long - b.long);
  return (parsed.find((p) => p.long >= MIN_LONG_SIDE) ?? parsed[parsed.length - 1])?.s;
}

export function LiveCamera({ active, accent, onSaved, onSaveError }: Props) {
  const cam = useRef<CameraView | null>(null),
    ready = useRef(false),
    recording = useRef<Promise<{ uri: string } | undefined> | null>(null),
    switching = useRef(false), // the effect is restarting in frames-only mode, not ending the session
    saved = useRef(onSaved),
    failed = useRef(onSaveError);
  saved.current = onSaved;
  failed.current = onSaveError;
  const [permission, requestPermission] = useCameraPermissions();
  const granted = !!permission?.granted;
  const [err, setErr] = useState(""),
    [last, setLast] = useState<LiveFrame | null>(null),
    [fps, setFps] = useState(0),
    [toast, setToast] = useState<LiveEvent | null>(null),
    [pictureSize, setPictureSize] = useState<string | undefined>(),
    [videoOk, setVideoOk] = useState(RECORD_VIDEO),
    [isRecording, setIsRecording] = useState(false),
    // keeps the camera mounted after `active` turns off until the recording is finalised and uploaded
    [phase, setPhase] = useState<"off" | "live" | "saving">("off"),
    seenShot = useRef("");
  const videoMode = RECORD_VIDEO && videoOk;
  const game = last?.game ?? null;
  // newest shot; its verdict can flip (miss -> make) as later frames arrive, so the pop-up follows it
  const shot = game?.events.find((e) => e.type === "shot") ?? null;
  const shotKey = shot ? `${shot.t}-${shot.made}` : "";
  useEffect(() => {
    if (!shot || shotKey === seenShot.current) return;
    seenShot.current = shotKey;
    setToast(shot);
    const id = setTimeout(() => setToast(null), 2500);
    return () => clearTimeout(id);
  }, [shotKey]);

  useEffect(() => {
    if (active && permission && !permission.granted && permission.canAskAgain) requestPermission();
  }, [active, permission?.granted]);

  useEffect(() => {
    if (!active || !granted) return;
    setPhase("live");
    let stop = false,
      started = false,
      inflight = 0,
      seq = 0,
      shown = 0,
      pictureFails = 0;
    const times: number[] = [];
    // the recorded video keeps the orientation the phone had when recording started; the grabbed frames follow the
    // phone. If it was turned for most of the session, the video is sideways, so the frames are saved instead.
    const orient = { first: null as boolean | null, same: 0, turned: 0 };
    const t0 = Date.now();

    // iPhone: record the real video alongside the frame grabs (muted, so no microphone permission is needed)
    async function startRecording() {
      if (!RECORD_VIDEO || !cam.current || recording.current) return;
      await sleep(300); // let the video output finish configuring after camera-ready
      if (stop || !cam.current) return;
      try {
        recording.current = cam.current.recordAsync({ maxDuration: 30 * 60, codec: "avc1" });
        recording.current.catch((e) => {
          console.warn(`[live] recording failed: ${(e as Error).message}`);
          recording.current = null;
          setIsRecording(false);
        });
        setIsRecording(true);
        console.log("[live] recording video");
      } catch (e) {
        console.warn(`[live] could not start recording: ${(e as Error).message}`);
        recording.current = null;
      }
    }

    async function grab(): Promise<string> {
      const pic = await cam.current!.takePictureAsync({ quality: 0.5, shutterSound: false });
      const big = Math.max(pic.width, pic.height);
      if (big <= SEND_LONG_SIDE) return pic.uri;
      const resize = pic.width >= pic.height ? { width: SEND_LONG_SIDE } : { height: SEND_LONG_SIDE };
      return (await manipulateAsync(pic.uri, [{ resize }], { compress: 0.6, format: SaveFormat.JPEG })).uri;
    }

    async function loop() {
      // onCameraReady does not always fire; after 2 s try anyway (takePictureAsync throws if it is not ready)
      while (!stop && (!cam.current || (!ready.current && Date.now() - t0 < 2000))) await sleep(50);
      if (stop) return;
      // picture mode: switch the camera to a ~720p picture size before grabbing (12 MP photos take ~1 s each)
      if (!videoMode && !pictureSize) {
        try {
          const size = pickSize(await cam.current!.getAvailablePictureSizesAsync());
          if (size) {
            console.log(`[live] picture size ${size}`);
            setPictureSize(size);
            await sleep(500); // the session reconfigures
          }
        } catch (e) {
          console.warn(`[live] picture sizes unavailable: ${(e as Error).message}`);
        }
      }
      await startRecording();
      while (!stop) {
        if (inflight >= IN_FLIGHT) {
          await sleep(5);
          continue;
        }
        let uri: string;
        try {
          uri = await grab();
          pictureFails = 0;
        } catch (e) {
          if (stop) break;
          const msg = (e as Error).message;
          console.warn(`[live] grabbing a frame failed: ${msg}`);
          // iPhone: if frames cannot be grabbed while recording, give up the recording and keep live detection
          if (videoMode && ++pictureFails >= 5) {
            console.warn("[live] frames fail while recording; switching to frames only");
            switching.current = true;
            setVideoOk(false);
            return; // the effect restarts in picture mode
          }
          setErr(`Live detection stopped while grabbing a frame: ${msg}`);
          await sleep(300);
          continue;
        }
        if (stop) break;
        const mine = ++seq;
        inflight++;
        liveFrame({ uri })
          .then((f) => {
            if (stop || mine < shown) return; // an older frame answered late: keep the newer one on screen
            if (!shown) console.log(`[live] first frame analysed: ${f.width}x${f.height}, ${f.players.length} players`);
            shown = mine;
            const wide = f.width > f.height;
            if (orient.first === null) orient.first = wide;
            if (wide === orient.first) orient.same++;
            else orient.turned++;
            setLast(f);
            const now = Date.now();
            times.push(now);
            while (times.length && now - times[0] > 2000) times.shift();
            setFps(times.length / 2);
            setErr("");
          })
          .catch((e) => {
            if (stop) return;
            const msg = (e as Error).message;
            console.warn(`[live] sending a frame failed: ${msg}`);
            setErr(`Live detection stopped while sending a frame: ${msg}`);
          })
          .finally(() => {
            inflight--;
          });
      }
    }

    (async () => {
      try {
        await liveStart(true); // the backend keeps the frames too, in case the video recording fails
        started = true;
        console.log(`[live] session started (${videoMode ? "recording video" : "frames only"})`);
      } catch (e) {
        console.warn(`[live] starting the session failed: ${(e as Error).message}`);
        setErr(`${(e as Error).message}. Is the NextRun API running?`);
      }
      if (!stop) loop();
    })();

    return () => {
      stop = true;
      seenShot.current = "";
      const rec = recording.current;
      recording.current = null;
      setIsRecording(false);
      if (switching.current) {
        switching.current = false;
        if (rec) cam.current?.stopRecording();
      } else {
        // the session is over: save it
        setPhase("saving");
        save(rec, started, orient.turned > orient.same).finally(() => {
          ready.current = false;
          setLast(null);
          setFps(0);
          setPhase("off");
        });
      }
    };

    async function save(rec: Promise<{ uri: string } | undefined> | null, wasStarted: boolean, turned: boolean) {
      if (rec && turned) {
        console.log("[live] the phone was turned after recording started: saving the frames instead of the video");
        cam.current?.stopRecording();
        rec.catch(() => {});
      } else if (rec) {
        try {
          cam.current?.stopRecording();
          const v = await rec;
          if (v?.uri) {
            const name = `live-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.mov`;
            console.log("[live] uploading the recorded video");
            const g = await uploadGame({ uri: v.uri, name, mimeType: "video/quicktime" });
            liveStop();
            saved.current?.(g);
            return;
          }
        } catch (e) {
          console.warn(`[live] uploading the recording failed, saving the frames instead: ${(e as Error).message}`);
        }
      }
      if (!wasStarted) return;
      try {
        saved.current?.(await liveSave());
      } catch (e) {
        failed.current?.((e as Error).message);
      }
    }
  }, [active, granted, videoOk]);

  if (!active && phase === "off") return null;
  if (!granted) {
    return (
      <View style={[styles.box, { borderColor: accent, marginBottom: 12 }]}>
        <Text style={{ color: accent, marginBottom: 10 }}>NextRun needs the camera to track the game live.</Text>
        {permission && !permission.canAskAgain ? (
          <Text style={{ color: "#888", fontSize: 12 }}>
            Camera access is turned off. Turn it on for Expo Go in your phone's Settings, then come back.
          </Text>
        ) : (
          <Pressable onPress={requestPermission} style={[styles.button, { backgroundColor: accent }]}>
            <Text style={{ color: "#000", fontWeight: "700" }}>Allow camera</Text>
          </Pressable>
        )}
      </View>
    );
  }

  const aspect = last ? last.width / last.height : 3 / 4;
  return (
    <View style={{ marginBottom: 12 }}>
      <View style={{ width: "100%", aspectRatio: aspect, borderRadius: 24, overflow: "hidden", backgroundColor: "#000" }}>
        <CameraView
          ref={cam}
          style={StyleSheet.absoluteFill}
          facing="back"
          animateShutter={false}
          mode={videoMode ? "video" : "picture"}
          mute
          videoQuality="720p"
          videoBitrate={6_000_000}
          pictureSize={videoMode ? undefined : pictureSize}
          onCameraReady={() => {
            ready.current = true;
            console.log("[live] camera ready");
          }}
          onMountError={(e) => {
            console.warn(`[live] camera failed to start: ${e.message}`);
            setErr(`Camera unavailable: ${e.message}`);
          }}
        />
        {last && <SmoothOverlay f={last} accent={accent} />}
        <Text style={[styles.pill, { top: 10, left: 10, color: "#ef4444" }]}>
          {phase === "saving"
            ? "Saving the video…"
            : `● ${isRecording ? "REC" : "LIVE"} · ${fps.toFixed(1)} fps${last ? ` · ${last.ms} ms` : ""}`}
        </Text>
        {game && (
          <Text style={[styles.pill, { top: 10, right: 10, color: "#fff" }]}>
            {game.totals.points} PTS · {game.totals.makes}/{game.totals.shots} FG
          </Text>
        )}
        {toast && (
          <View style={[styles.toast, { backgroundColor: toast.made ? accent : "rgba(0,0,0,.75)" }]}>
            <Text style={{ color: toast.made ? "#000" : "#fff", fontSize: 22, fontWeight: "800", letterSpacing: 1 }}>
              {toast.made ? `MADE +${toast.points}${toast.three ? " · 3PT" : ""}` : "MISS"}
              {toast.player ? <Text style={{ fontSize: 12, fontWeight: "600" }}>{`  ${who(toast.player)}`}</Text> : null}
            </Text>
          </View>
        )}
      </View>
      {err ? <Text style={{ color: "#ef4444", marginTop: 8, fontSize: 12 }}>{err}</Text> : <DetectChips last={last} accent={accent} />}
      <LiveStats game={game} accent={accent} />
    </View>
  );
}

// --- smooth overlay -------------------------------------------------------------------------------------------
// Answers arrive several times a second; drawing each one as it lands makes the boxes jump. Instead every player
// (by track id), the ball and the hoops slide from where they are drawn now to the new answer over about one
// answer interval, redrawn at ~30 fps.
type Box = [number, number, number, number];
type Pose = { bbox: Box; kp?: [number, number, number][] };
type Shown = { players: Map<number, Pose>; ball: [number, number] | null };

const lerp = (a: number, b: number, k: number) => a + (b - a) * k;
const lerpBox = (a: Box, b: Box, k: number): Box => [lerp(a[0], b[0], k), lerp(a[1], b[1], k), lerp(a[2], b[2], k), lerp(a[3], b[3], k)];

function SmoothOverlay({ f, accent }: { f: LiveFrame; accent: string }) {
  const [, tick] = useState(0);
  const anim = useRef<{ from: Shown; to: LiveFrame; t0: number; dur: number; lastArrival: number } | null>(null);
  const shownNow = useRef<Shown>({ players: new Map(), ball: null });

  // a new answer: start sliding from what is on screen right now
  if (anim.current?.to !== f) {
    const now = Date.now();
    const prev = anim.current;
    const gap = prev ? now - prev.lastArrival : 150;
    const dur = Math.min(350, Math.max(60, prev ? 0.7 * prev.dur + 0.3 * gap : gap));
    anim.current = { from: shownNow.current, to: f, t0: now, dur, lastArrival: now };
  }

  useEffect(() => {
    let id = 0,
      odd = false;
    const step = () => {
      odd = !odd;
      if (odd) tick((n) => n + 1); // every other display frame: ~30 fps is smooth and keeps the JS thread free
      const a = anim.current;
      if (a && Date.now() - a.t0 < a.dur + 50) id = requestAnimationFrame(step);
      else id = 0;
    };
    id = requestAnimationFrame(step);
    return () => cancelAnimationFrame(id);
  }, [f]);

  const a = anim.current!;
  const k = Math.min(1, (Date.now() - a.t0) / a.dur);
  const ease = 1 - (1 - k) * (1 - k);
  const players = new Map<number, Pose>();
  for (const p of f.players) {
    const from = a.from.players.get(p.track_id);
    const kp = p.keypoints;
    players.set(p.track_id, {
      bbox: from ? lerpBox(from.bbox, p.bbox, ease) : p.bbox,
      kp:
        kp && from?.kp && from.kp.length === kp.length
          ? kp.map((pt, i) => [lerp(from.kp![i][0], pt[0], ease), lerp(from.kp![i][1], pt[1], ease), pt[2]] as [number, number, number])
          : kp,
    });
  }
  const ball: [number, number] | null = f.ball
    ? a.from.ball
      ? [lerp(a.from.ball[0], f.ball.xy[0], ease), lerp(a.from.ball[1], f.ball.xy[1], ease)]
      : f.ball.xy
    : null;
  shownNow.current = { players, ball };

  const u = f.width / 640; // line widths scale with the frame
  return (
    <Svg style={StyleSheet.absoluteFill} viewBox={`0 0 ${f.width} ${f.height}`} preserveAspectRatio="none">
      {f.rims.map((r, i) => {
        const [x1, y1, x2, y2] = r.bbox;
        return (
          <G key={`r${i}`}>
            <Rect x={x1} y={y1} width={x2 - x1} height={y2 - y1} fill="none" stroke="#f97316" strokeOpacity={r.agrees_with_court === false ? 0.6 : 1} strokeWidth={2.5 * u} />
            <Label text={r.hoop ? `HOOP ${r.hoop}` : "HOOP"} x={x1} y={y1} bg="#f97316" u={u} />
          </G>
        );
      })}
      {f.players.map((p) => {
        const s = players.get(p.track_id)!;
        const [x1, y1, x2, y2] = s.bbox;
        const col = p.has_ball ? accent : (p.zone && ZONE_COLOR[p.zone]) || "#e5e7eb";
        const k = s.kp;
        return (
          <G key={`p${p.track_id}`}>
            {k &&
              BONES.map(([a, b]) =>
                k[a][2] < 0.3 || k[b][2] < 0.3 ? null : (
                  <Line key={`${a}-${b}`} x1={k[a][0]} y1={k[a][1]} x2={k[b][0]} y2={k[b][1]} stroke={col} strokeOpacity={0.8} strokeWidth={2 * u} />
                ),
              )}
            <Rect x={x1} y={y1} width={x2 - x1} height={y2 - y1} fill="none" stroke={col} strokeWidth={(p.has_ball ? 3 : 1.8) * u} />
            <Label text={`#${p.track_id}${p.zone ? " " + p.zone : ""}${p.has_ball ? " ●" : ""}`} x={x1} y={y1} bg={col} u={u} />
          </G>
        );
      })}
      {f.ball_candidates.map((b, i) => (
        <Circle key={`c${i}`} cx={b.xy[0]} cy={b.xy[1]} r={Math.max(4 * u, b.r)} fill="none" stroke="#facc15" strokeOpacity={0.4} strokeWidth={u} />
      ))}
      {f.ball && ball && (
        <Circle cx={ball[0]} cy={ball[1]} r={Math.max(6 * u, (f.ball.r ?? 6) + 3 * u)} fill="none" stroke="#facc15" strokeWidth={3 * u} />
      )}
    </Svg>
  );
}

function Label({ text, x, y, bg, u }: { text: string; x: number; y: number; bg: string; u: number }) {
  const h = 15 * u,
    w = text.length * 6.6 * u + 8 * u, // no text measuring in SVG: approximate the width from the length
    ty = y - h < 0 ? y : y - h;
  return (
    <G>
      <Rect x={x} y={ty} width={w} height={h} fill={bg} />
      <SvgText x={x + 4 * u} y={ty + 11 * u} fontSize={11 * u} fontWeight="600" fill="#000">
        {text}
      </SvgText>
    </G>
  );
}

const styles = StyleSheet.create({
  box: { padding: 16, borderRadius: 24, borderWidth: 1 },
  button: { alignSelf: "flex-start", paddingHorizontal: 16, paddingVertical: 10, borderRadius: 999 },
  pill: {
    position: "absolute",
    backgroundColor: "rgba(0,0,0,.65)",
    fontSize: 11,
    fontWeight: "700",
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 999,
    overflow: "hidden",
  },
  toast: {
    position: "absolute",
    alignSelf: "center",
    top: "38%",
    paddingHorizontal: 18,
    paddingVertical: 8,
    borderRadius: 14,
  },
});
