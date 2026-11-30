import React, { useState } from "react";
import { View, Platform, Pressable, TextInput, Switch, ScrollView } from "react-native";
import { useApp, heightLabel, weightLabel } from "../state/AppContext";
import { keepImage } from "../state/storage";
import { Art, Button, Card, Chip, IconButton, Row, Section, Stats, T, Chips } from "../components/ui";
import { PlayerCard, TitleBadge, type PlayerCardTier } from "../components/PlayerCard";
import { ProfilePlayerCard, usePlayerCardProps } from "../components/ProfilePlayerCard";
import { PhotoEditFlow } from "../components/cardPhoto/PhotoEditFlow";
import { nrEval, NR_TRACKS } from "../state/progression";
import { CARD_TIERS, CARD_MIN, FINISHES, PRESETS, DEFAULT_APPEARANCE, safeTier, safeFinish, validColor, type Finish } from "../cards/options";
import universities from "../data/universities.json";
import { assets } from "../theme/assets";
import { LinearGradient } from "expo-linear-gradient";
import type { CardPhoto } from "../types/cardPhoto";
export function Profile() {
  const { data, go, setEditing, setHistoryTab, title } = useApp(),
    ev = nrEval(data.games);
  return (
    <>
      <Row style={{ justifyContent: "space-between" }}>
        <View>
          <T kind="hud">You</T>
          <T kind="h2">Player card</T>
        </View>
        <IconButton
          name="gear"
          label="Settings"
          onPress={() => go("settings")}
        />
      </Row>
      <View
        style={{
          paddingTop: 18,
          paddingBottom: 4,
          marginTop: 14,
          marginBottom: 10,
          borderRadius: 24,
          overflow: "hidden",
        }}
      >
        <Art
          name="net"
          style={{
            position: "absolute",
            inset: 0,
            width: undefined,
            height: undefined,
          }}
        />
        <ProfilePlayerCard />
      </View>
      <Button onPress={() => go("history")}>History &amp; NBA Mastery</Button>
      <Button primary onPress={() => go("cardBuilder")}>
        Customize player card
      </Button>
      <Section>Body &amp; position</Section>
      <Card>
        <Stats
          items={[
            [heightLabel(data.height, data.heightUnit), "HEIGHT"],
            [weightLabel(data.weight, data.weightUnit), "WEIGHT"],
            [data.position || "—", "POSITION"],
          ]}
        />
        <Row style={{ marginTop: 12, justifyContent: "space-between" }}>
          <T kind="mono" style={{ flex: 1 }}>
            EXPERIENCE · {(data.experience || "—").toUpperCase()}
          </T>
          <Chip
            onPress={() => {
              setEditing(true);
              go("height");
            }}
          >
            Edit
          </Chip>
        </Row>
        <Chip
          style={{ marginTop: 8, alignSelf: "flex-start" }}
          onPress={() => {
            setEditing(true);
            go("athlete");
          }}
        >
          Edit athlete
        </Chip>
      </Card>
      <Section>Titles</Section>
      <Card>
        <Row style={{ gap: 4, justifyContent: "space-between" }}>
          {NR_TRACKS.map((t) => (
            <View key={t.k} style={{ alignItems: "center", flex: 1, gap: 3 }}>
              <TitleBadge
                name={t.k}
                size={44}
                rank={ev.ranks[t.k]}
                locked={!ev.ranks[t.k]}
              />
              <T kind="mono" style={{ fontSize: 8.5, textAlign: "center" }}>
                {t.name}
              </T>
            </View>
          ))}
        </Row>
        <Row style={{ marginTop: 12, justifyContent: "space-between" }}>
          <T kind="mono" style={{ flex: 1 }}>
            {Object.keys(ev.spec).length} / 19 SPECIAL · {title.toUpperCase()}
          </T>
          <Chip
            onPress={() => {
              setHistoryTab("Titles");
              go("history");
            }}
          >
            Open
          </Chip>
        </Row>
      </Card>
      <Section>Equipped title</Section>
      <Card>
        <Row style={{ justifyContent: "space-between" }}>
          <T kind="strong" style={{ flex: 1 }}>
            {title}
          </T>
          <Chip
            onPress={() => {
              setHistoryTab("Titles");
              go("history");
            }}
          >
            Change
          </Chip>
        </Row>
      </Card>
      {!!data.games.length && (
        <>
          <Section>Recent activity</Section>
          {data.games
            .slice(-4)
            .reverse()
            .map((g) => (
              <Card key={g.id} style={{ paddingVertical: 12, marginBottom: 8 }}>
                <Row style={{ justifyContent: "space-between" }}>
                  <T style={{ fontSize: 13 }}>{g.date} · Logged game</T>
                  <T kind="mono">
                    {g.pts} pts · {g.ast} ast · {g.reb} reb
                  </T>
                </Row>
              </Card>
            ))}
        </>
      )}
    </>
  );
}
export function CardBuilder() {
  const { data, setData, go } = useApp();
  const props = usePlayerCardProps();
  const [tier, setTier] = useState<PlayerCardTier>(props.tier);
  const peak = props.peak ?? 55;
  const [appearance,setAppearance] = useState(props.appearance ?? DEFAULT_APPEARANCE);
  const [hex,setHex] = useState(appearance.color ?? '');
  const [school,setSchool] = useState(data.universityId ?? data.club?.uid ?? '');
  const [photo, setPhoto] = useState<CardPhoto | null>(props.photo ?? null);
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  async function durable(uri: string) {
    if (Platform.OS !== "web") return keepImage(uri);
    if (uri.startsWith("data:")) return uri;
    const blob = await (await fetch(uri)).blob();
    return new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }
  async function save() {
    setSaving(true); setError("");
    try {
      const saved = photo ? { ...photo, originalUri: await durable(photo.originalUri), cutoutUri: photo.cutoutUri ? await durable(photo.cutoutUri) : null } : null;
      setData(d => ({ ...d, cardTier: safeTier(tier,peak), cardAppearance:{...appearance,finish:safeFinish(appearance.finish,peak)}, universityId:school, cardPhoto: saved }));
      go("profile");
    } catch { setError("Could not save the photo. Try again."); }
    finally { setSaving(false); }
  }
  return <>
    <Row><Button onPress={() => go("profile")}>‹</Button><T kind="h2">Customize player card</T></Row>
    {editing ? <PhotoEditFlow initialPhoto={photo} previewProps={{...props,appearance,schoolLogo:assets[`uni-${school}`]}} initialTier={tier}
      onSave={(next, selectedTier) => { setPhoto(next); setTier(safeTier(selectedTier,peak)); setEditing(false); }}
      onCancel={() => setEditing(false)} /> : <>
      <View style={{ width: "100%", maxWidth: 290, alignSelf: "center", marginVertical: 12 }}><PlayerCard {...props} tier={tier} photo={photo} appearance={appearance} schoolLogo={assets[`uni-${school}`]} /></View>
      <Card><T kind="h3">Card designs</T><ScrollView horizontal showsHorizontalScrollIndicator={false}>{CARD_TIERS.map(id=><Pressable key={id} disabled={peak<CARD_MIN[id]} onPress={()=>setTier(id)} style={{width:104,marginRight:10,opacity:peak<CARD_MIN[id] ? .5 : 1,borderWidth:2,borderColor:tier===id?'#FF6A00':'transparent',padding:4}}><PlayerCard {...props} tier={id} peak={99} appearance={appearance} interactive={false}/><T>{id.toUpperCase()}</T><T kind="mono">{peak<CARD_MIN[id]?`Locked · ${CARD_MIN[id]} OVR`:tier===id?'Selected':'Unlocked'}</T></Pressable>)}</ScrollView></Card>
      <Card><T kind="h3">Card color</T><View style={{flexDirection:'row',flexWrap:'wrap',gap:8,marginVertical:10}}>{PRESETS.map(c=><Pressable key={c} accessibilityLabel={c} onPress={()=>{setHex(c);setAppearance(a=>({...a,color:c}));}} style={{width:36,height:36,borderRadius:18,backgroundColor:c,borderWidth:appearance.color===c?3:1,borderColor:'#999'}}/>)}</View><T>Custom color (any six-digit hex)</T><TextInput autoCapitalize="characters" value={hex} placeholder="#FF6A00" placeholderTextColor="#888" onChangeText={v=>{setHex(v);if(validColor(v))setAppearance(a=>({...a,color:v}));}} style={{color:'#FF6A00',borderWidth:1,borderColor:'#888',padding:10,borderRadius:8,marginVertical:8}}/><Button onPress={()=>{setHex('');setAppearance(a=>({...a,color:null}));}}>Original artwork colors</Button></Card>
      <Card><T kind="h3">Metallic finish</T>{(Object.keys(FINISHES) as Finish[]).map(id=><Pressable key={id} disabled={peak<FINISHES[id].min} onPress={()=>setAppearance(a=>({...a,finish:id}))} style={{flexDirection:'row',alignItems:'center',gap:10,padding:8,opacity:peak<FINISHES[id].min ? .5 : 1,borderWidth:appearance.finish===id?2:0,borderColor:'#FF6A00'}}><LinearGradient colors={[...FINISHES[id].colors] as [string,string,...string[]]} style={{width:40,height:40,borderRadius:8}}/><View><T>{id.toUpperCase()}</T><T kind="mono">{peak<FINISHES[id].min?`Locked · ${FINISHES[id].min} OVR`:'Unlocked'}</T></View></Pressable>)}<Row><T>Metallic shine</T><Switch value={appearance.shine} onValueChange={shine=>setAppearance(a=>({...a,shine}))}/></Row></Card>
      <Card><T kind="h3">University logo</T><ScrollView horizontal><Chip selected={!school} onPress={()=>setSchool('')}>None</Chip>{universities.filter(u=>u.asset).map(u=><Chip key={u.id} selected={school===u.id} onPress={()=>setSchool(u.id)}>{school===u.id?'✓ ':''}{u.short}</Chip>)}</ScrollView></Card>
      <Button onPress={() => setEditing(true)}>{photo ? "Edit player photo" : "Add player photo"}</Button>
      {photo && <Button onPress={() => setPhoto(null)}>Remove photo</Button>}
      {error ? <T>{error}</T> : null}
      <Button primary onPress={save} disabled={saving}>{saving ? "Saving…" : "Save player card"}</Button>
    </>}
  </>;
}
