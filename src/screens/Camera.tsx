import React, { useEffect, useState } from "react";
import { Platform, Pressable, View } from "react-native";
import { useApp } from "../state/AppContext";
import { Art, Badge, Button, Card, Chips, Row, Segments, T } from "../components/ui";
import { accent } from "../theme/tokens";
import { useLive } from "../live/kit";
import { LiveCamera } from "../live/LiveCamera";
import { Queue, UploadFootage } from "../live/UploadFootage";
import { ModelMetrics } from "../live/ModelMetrics";
import { GameStatus, uploadGame } from "../live/api";

// The club hub's Upload tab shows the same upload card.
export { UploadFootage };

const clock = (sec: number) =>
  `${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`;

export function Camera() {
  const { data, colors, go, setHistoryTab, setLogging, completeQuest } = useApp(),
    { s, patch } = useLive(),
    [now, setNow] = useState(Date.now()),
    [saveErr, setSaveErr] = useState(""),
    [roster, setRoster] = useState<Record<string, string>>({});
  useEffect(() => {
    if (!s.recording) return;
    const id = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(id);
  }, [s.recording]);
  // browser: the recorded clip is uploaded and analyzed like any other video
  async function saveRecording(file: File) {
    setSaveErr("");
    patch({ uploading: true });
    try {
      const game = await uploadGame({ uri: "", name: file.name, mimeType: file.type, file });
      patch({ gameId: game.id, uploadName: file.name, cameraTab: "Upload", uploading: false, recording: false });
    } catch (e) {
      patch({ uploading: false, recording: false });
      setSaveErr(`Could not upload the recording: ${(e as Error).message}`);
    }
  }
  // phone: the backend saved the live session's frames as a game; show its full analysis on the Upload tab
  function sessionSaved(game: GameStatus) {
    patch({ gameId: game.id, uploadName: game.name, cameraTab: "Upload", uploading: false, recording: false });
  }
  function sessionFailed(message: string) {
    patch({ uploading: false, recording: false });
    setSaveErr(`Could not save the live session: ${message}`);
  }
  const elapsed = clock(Math.max(0, Math.floor((now - s.startedAt) / 1000)));
  return (
    <>
      <Row style={{ justifyContent: "space-between" }}>
        <View>
          <T kind="hud">Scouting</T>
          <T kind="h2">Scouting camera</T>
        </View>
        <Badge>{s.recording ? "● REC" : "READY"}</Badge>
      </Row>
      <View style={{ marginTop: 14 }}>
        <Segments
          options={["Live", "Upload", "Library", "Models"]}
          value={s.cameraTab}
          onChange={(cameraTab) => patch({ cameraTab })}
        />
      </View>
      {s.cameraTab === "Upload" ? (
        <UploadFootage />
      ) : s.cameraTab === "Library" ? (
        <Queue />
      ) : s.cameraTab === "Models" ? (
        <ModelMetrics />
      ) : (
        <>
          <Segments
            options={["Casual Pickup", "Tournament Game", "Solo Drills"]}
            value={s.mode}
            onChange={(mode) => patch({ mode })}
          />
          <LiveCamera
            active={s.recording}
            accent={accent}
            onRecorded={saveRecording}
            onSaved={sessionSaved}
            onSaveError={sessionFailed}
          />
          {!s.recording && (
            <View
              style={{
                height: 238,
                borderRadius: 24,
                borderWidth: 1,
                borderColor: colors.edge,
                overflow: "hidden",
                marginBottom: 12,
              }}
            >
              <Art name="court" />
              <Art
                name="court-guide"
                resizeMode="stretch"
                style={{ position: "absolute", inset: 0, width: undefined, height: undefined }}
              />
              {[
                [12, 12],
                [undefined, 12],
                [12, undefined],
                [undefined, undefined],
              ].map(([l, t], i) => (
                <View
                  key={i}
                  style={{
                    position: "absolute",
                    left: l,
                    top: t,
                    right: l === undefined ? 12 : undefined,
                    bottom: t === undefined ? 12 : undefined,
                    width: 24,
                    height: 24,
                    borderWidth: 2.5,
                    borderColor: accent,
                    borderRightWidth: l ? 0 : 2.5,
                    borderLeftWidth: l ? 2.5 : 0,
                    borderBottomWidth: t ? 0 : 2.5,
                    borderTopWidth: t ? 2.5 : 0,
                  }}
                />
              ))}
              <View style={{ position: "absolute", right: 44, top: 14 }}>
                <Badge>{s.uploading ? "SAVING…" : "READY · LIVE AI"}</Badge>
              </View>
              <T kind="hud" style={{ position: "absolute", left: 44, bottom: 16 }}>
                Align court lines to guide
              </T>
            </View>
          )}
          {!!saveErr && <T style={{ color: "#ef4444", marginBottom: 8 }}>{saveErr}</T>}
          <Card>
            <Row style={{ justifyContent: "space-between" }}>
              <T kind="h3">Roster</T>
              <T kind="mono">
                Team A · {Object.values(roster).filter((v) => v === "A").length} | Team B ·{" "}
                {Object.values(roster).filter((v) => v === "B").length}
              </T>
            </Row>
            {data.friends.length === 0 && (
              <T kind="muted" style={{ marginTop: 8 }}>
                Players are found and tracked automatically. Add friends to tag them to a team.
              </T>
            )}
            {data.friends.map((f) => (
              <Row
                key={f.name}
                style={{
                  paddingVertical: 9,
                  justifyContent: "space-between",
                  borderTopWidth: 1,
                  borderTopColor: colors.border,
                }}
              >
                <T>{f.name}</T>
                <Chips
                  options={["–", "A", "B"]}
                  value={roster[f.name] || "–"}
                  onChange={(v) => setRoster((r) => ({ ...r, [f.name]: v }))}
                />
              </Row>
            ))}
          </Card>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={s.recording ? "Stop live session" : "Start live session"}
            disabled={s.uploading && !s.recording}
            onPress={() => {
              setNow(Date.now());
              if (s.recording) {
                setSaveErr("");
                completeQuest("rec");
              }
              // phone: stopping saves the session on the backend, so show "Saving" until it answers
              patch({
                recording: !s.recording,
                startedAt: Date.now(),
                ...(s.recording && Platform.OS !== "web" ? { uploading: true } : {}),
              });
            }}
            style={{
              width: 84,
              height: 84,
              borderRadius: 84,
              borderWidth: 3,
              borderColor: accent,
              backgroundColor: colors.surface,
              alignSelf: "center",
              alignItems: "center",
              justifyContent: "center",
              marginVertical: 8,
              opacity: s.uploading && !s.recording ? 0.5 : 1,
            }}
          >
            <View
              style={{
                width: s.recording ? 28 : 56,
                height: s.recording ? 28 : 56,
                borderRadius: s.recording ? 7 : 56,
                backgroundColor: "#ef4444",
              }}
            />
          </Pressable>
          <T kind="mono" style={{ textAlign: "center" }}>
            {s.recording
              ? `● ${elapsed} · ${s.mode} with live detection… tap to stop and analyze`
              : s.uploading
                ? Platform.OS === "web"
                  ? "Uploading recording…"
                  : "Saving the session for full analysis…"
                : "Tap to start a live session"}
          </T>
          <Card style={{ marginTop: 14 }}>
            <T kind="muted" style={{ marginBottom: 8 }}>
              No camera handy? You can still log a game by hand to earn XP, MVPs and titles.
            </T>
            <Button
              style={{ alignSelf: "flex-start", marginBottom: 0, paddingVertical: 10 }}
              onPress={() => {
                setLogging(true);
                setHistoryTab("Sessions");
                go("history");
              }}
            >
              Log a game
            </Button>
          </Card>
        </>
      )}
    </>
  );
}
