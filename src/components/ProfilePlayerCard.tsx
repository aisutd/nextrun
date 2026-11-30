import React from "react";
import universities from "../data/universities.json";
import { T } from "./ui";
import { View } from "react-native";
import { PlayerCard, type PlayerCardProps } from "./PlayerCard";
import { useApp } from "../state/AppContext";
import { nrEval } from "../state/progression";
import { assets } from "../theme/assets";
import { DEFAULT_APPEARANCE, safeTier, safeFinish } from "../cards/options";
import { nrAvg } from "../state/mastery";
import type { AppData } from "../state/types";
import type { CardPhoto } from "../types/cardPhoto";

export function savedCardPhoto(data: AppData): CardPhoto | null {
  if (data.cardPhoto !== undefined) return data.cardPhoto;
  return data.card.useCustom && data.card.image ? {
    originalUri: data.card.image, cutoutUri: null, mode: "framed",
    transform: { scale: 1, x: 0, y: 0 }, updatedAt: 0,
  } : null;
}
export function usePlayerCardProps(): PlayerCardProps {
  const { data, overall } = useApp();
  const avg = nrAvg(data.games);
  const fmt = (n: number | null | undefined, suffix = "") => n == null ? "—" : n.toFixed(1) + suffix;
  const peak = Math.max(overall, data.maxOvr ?? 55);
  const ev = nrEval(data.games);
  const badges = [...Object.keys(ev.spec).map(name=>({name,rank:undefined as number|undefined})), ...Object.entries(ev.ranks).filter(([,rank])=>rank>0).sort((a,b)=>b[1]-a[1]).map(([name,rank])=>({name,rank}))].filter(b=>assets[`badge-${b.name}`]);
  const equipped = data.equipped;
  badges.sort((a,b)=>Number(b.name===equipped?.key)-Number(a.name===equipped?.key));
  const appearance = {...DEFAULT_APPEARANCE,...data.cardAppearance};
  const games = data.games.filter(g => g && g.pts != null);
  const decided = games.filter(g => g.res === "W" || g.res === "L" || g.res === "T");
  const wins = decided.filter(g => g.res === "W").length;
  const schoolId = data.universityId ?? data.club?.uid ?? "";
  const total = (key: "pts" | "reb" | "ast") => games.reduce((sum,g) => sum + (g[key] || 0), 0);
  return {
    career: { games: games.length, winRate: decided.length ? fmt(100*wins/decided.length, "%") : "—", points: total("pts"), rebounds: total("reb"), assists: total("ast"), university: universities.find(u=>u.id===schoolId)?.short },
    peak, appearance:{...appearance,finish:safeFinish(appearance.finish,peak)}, badges:badges.slice(0,3), schoolLogo:assets[`uni-${data.universityId ?? data.club?.uid ?? ''}`],
    tier: safeTier(data.cardTier,peak), photo: savedCardPhoto(data),
    rating: overall, position: data.position || "—", name: data.handle || "Player",
    stats: { pts: fmt(avg?.ppg), reb: fmt(avg?.rpg), ast: fmt(avg?.apg), threePoint: fmt(avg?.tp, "%"), fieldGoal: fmt(avg?.fg, "%") },
  };
}
export function ProfilePlayerCard() {
  const props = usePlayerCardProps();
  return <View className="w-full self-center" style={{ maxWidth: 290, marginVertical: 12 }}><PlayerCard {...props} /><View style={{alignItems:"center",marginTop:4}}><T kind="mono">Tap card to flip</T></View></View>;
}
