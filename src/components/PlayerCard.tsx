import React, {useEffect, useRef, useState} from 'react';
import {Animated, Easing, Pressable, ImageSourcePropType} from 'react-native';
import {LinearGradient} from 'expo-linear-gradient';
import {DEFAULT_APPEARANCE, FINISHES, safeFinish, safeTier, validColor, type Appearance, type PlayerCardTier} from '../cards/options';
export type {PlayerCardTier} from '../cards/options';
import {
  Image,
  StyleProp,
  StyleSheet,
  Text,
  View,
  ViewStyle,
} from 'react-native';
import {T} from './ui';
import {assets} from '../theme/assets';
import {CardPhotoSlot} from './cardPhoto/CardPhotoSlot';
import type {CardPhoto} from '../types/cardPhoto';



export type PlayerCardStats = {
  pts: number | string;
  reb: number | string;
  ast: number | string;
  threePoint: number | string;
  fieldGoal: number | string;
};

export type PlayerCardProps = {
  tier: PlayerCardTier;
  photo?: CardPhoto | null;
  rating: number | string;
  position: string;
  name: string;
  stats: PlayerCardStats;
  style?: StyleProp<ViewStyle>;
  peak?: number;
  appearance?: Appearance;
  badges?: {name:string;rank?:number}[];
  schoolLogo?: ImageSourcePropType;
  interactive?: boolean;
};

const CARD_ART = {
  standard: {
    background: require('../assets/player-cards/standard-background.png'),
    frame: require('../assets/player-cards/standard-frame.png'),
  },
  club: {
    background: require('../assets/player-cards/club-background.png'),
    frame: require('../assets/player-cards/club-frame.png'),
  },
  elite: {
    background: require('../assets/player-cards/elite-background.png'),
    frame: require('../assets/player-cards/elite-frame.png'),
  },
  legacy: {
    background: require('../assets/player-cards/legacy-background.png'),
    frame: require('../assets/player-cards/legacy-frame.png'),
  },
} as const;

const STAT_ITEMS: Array<{key: keyof PlayerCardStats; label: string}> = [
  {key: 'pts', label: 'PPG'},
  {key: 'reb', label: 'RPG'},
  {key: 'ast', label: 'APG'},
  {key: 'threePoint', label: '3PT%'},
  {key:'fieldGoal',label:'FG%'},
];

export function PlayerCard({
  tier,
  photo,
  rating,
  position,
  name,
  stats,
  style, peak=55, appearance=DEFAULT_APPEARANCE, badges=[], schoolLogo, interactive=true,
}: PlayerCardProps) {
  const selected = safeTier(tier,peak);
  const art = CARD_ART[selected];
  const finish = safeFinish(appearance.finish,peak);
  const [back,setBack] = useState(false);
  const [width,setWidth] = useState(290);
  const sweep = useRef(new Animated.Value(0)).current;
  useEffect(()=>{
    if (!appearance.shine || finish==='standard' || width<120) return;
    const animation=Animated.loop(Animated.timing(sweep,{toValue:1,duration:4200,easing:Easing.linear,useNativeDriver:true}));
    animation.start(); return ()=>{animation.stop();sweep.setValue(0);};
  },[appearance.shine,finish,width,sweep]);
  const font = {standard:'Rajdhani-700',club:'Orbitron-800',elite:'Oswald-700',legacy:'PlayfairDisplay-800'}[selected];
  const color = appearance.color && validColor(appearance.color) ? appearance.color : null;


  return (
    <Pressable disabled={!interactive} accessibilityRole="button" accessibilityLabel={back?"Show card front":"Show card statistics"} onPress={()=>setBack(v=>!v)} onLayout={e=>setWidth(e.nativeEvent.layout.width)} style={[styles.card, style]}>
      <Image source={art.background} resizeMode="stretch" style={styles.fullLayer} />

      {color && <View pointerEvents="none" style={[styles.fullLayer,{backgroundColor:color,opacity:0.32}]} />}
      {!back && <View style={styles.playerPhoto}>
        <CardPhotoSlot photo={photo} fallbackPhoto={assets["avatar-dark"]} />
      </View>}

      <Image source={art.frame} resizeMode="stretch" style={styles.fullLayer} />

      {finish!=='standard' && <LinearGradient pointerEvents="none" colors={[...FINISHES[finish].colors] as [string,string,...string[]]} start={{x:0,y:0}} end={{x:1,y:1}} style={{position:'absolute',left:'12%',right:'12%',top:'81%',height:4,borderRadius:2}} />}
      {appearance.shine && finish!=='standard' && width>=120 && <Animated.View pointerEvents="none" style={{position:'absolute',top:0,bottom:0,width:45,opacity:0.22,transform:[{translateX:sweep.interpolate({inputRange:[0,1],outputRange:[-70,width+70]})},{skewX:'-15deg'}]}}><LinearGradient colors={['transparent','#ffffff','transparent']} start={{x:0,y:0}} end={{x:1,y:0}} style={StyleSheet.absoluteFill}/></Animated.View>}
      <View pointerEvents="none" style={styles.textLayer}>
        {!back && <>
        {schoolLogo && <Image source={schoolLogo} resizeMode="contain" style={{position:'absolute',right:'9%',top:'5%',width:'15%',height:'10%'}}/>}
        <View style={{position:'absolute',left:'74.5%',top:'23.5%',width:'17%',height:'39%',justifyContent:'space-around',alignItems:'center'}}>{badges.slice(0,3).map(b=><TitleBadge key={b.name} name={b.name} rank={b.rank} size={width*0.12}/>)}</View>
        <View style={styles.ratingBlock}>
          <Text numberOfLines={1} adjustsFontSizeToFit style={[styles.rating,{fontFamily:font,fontSize:width*0.18,lineHeight:width*0.24}]}>
            {rating}
          </Text>
          <Text numberOfLines={1} adjustsFontSizeToFit style={[styles.position,{fontSize:width*.065,lineHeight:width*.075}]}>
            {position.toUpperCase()}
          </Text>
        </View>

        <View style={styles.nameBlock}>
          <Text numberOfLines={1} adjustsFontSizeToFit style={[styles.name,{fontFamily:font,fontSize:width*0.105,lineHeight:width*0.12}]}>
            {name.toUpperCase()}
          </Text>
        </View>

        </>}
        {back && <View style={{position:"absolute",left:"12%",right:"12%",top:"15%",bottom:"14%",backgroundColor:"rgba(0,0,0,.8)",borderRadius:12,padding:10,justifyContent:"space-evenly"}}><Text numberOfLines={1} style={{color:"white",fontFamily:font,textAlign:"center",fontSize:width*.07}}>{name.toUpperCase()} · {rating} OVR</Text>{STAT_ITEMS.map(item=><View key={item.key} style={{flexDirection:"row",justifyContent:"space-between",alignItems:"center"}}><Text style={{color:"#ddd",fontWeight:"800"}}>{item.label}</Text><Text style={{color:"white",fontSize:width*.075,fontWeight:"900"}}>{stats[item.key]}</Text></View>)}</View>}
        {!back && <View style={styles.statsRow}>
          {STAT_ITEMS.map(item => (
            <View key={item.key} style={styles.stat}>
              <Text numberOfLines={1} adjustsFontSizeToFit style={[styles.statLabel,{fontSize:width*.038,lineHeight:width*.05}]}>
                {item.label}
              </Text>
              <Text numberOfLines={1} adjustsFontSizeToFit style={[styles.statValue,{fontSize:width*.046,lineHeight:width*.06}]}>
                {stats[item.key]}
              </Text>
            </View>
          ))}
        </View>}
      </View>
    </Pressable>
  );
}

export function TitleBadge({
  name,
  size = 46,
  rank,
  locked = false,
}: {
  name: string;
  size?: number;
  rank?: number;
  locked?: boolean;
}) {
  return (
    <View style={{ width: size, height: size, opacity: locked ? 0.5 : 1 }}>
      <Image
        source={assets[`badge-${name}`]}
        style={{
          width: size,
          height: size,
          borderRadius: size * 0.24,
          borderWidth: Math.max(1.5, size * 0.035),
          borderColor: locked ? "#6b6f7a" : "#FF6A00",
        }}
      />
      {rank !== undefined && (
        <View
          style={{
            position: "absolute",
            right: -size * 0.06,
            bottom: -size * 0.06,
            borderRadius: size * 0.17,
            backgroundColor: "#0b0b0e",
            paddingHorizontal: size * 0.07,
            borderWidth: 1.5,
            borderColor: "#FF6A00",
          }}
        >
          <T
            style={{
              fontSize: size * 0.22,
              color: "#fff",
              fontFamily: "Montserrat-800",
            }}
          >
            {locked ? "?" : rank === 10 ? "X" : rank}
          </T>
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    width: '100%',
    aspectRatio: 1060 / 1484,
    overflow: 'hidden',
  },
  fullLayer: {
    ...StyleSheet.absoluteFillObject,
    width: '100%',
    height: '100%',
  },
  playerPhoto: {
    position: 'absolute',
    left: '14.15%',
    top: '11.46%',
    width: '71.7%',
    height: '62%',
  },
  textLayer: {
    ...StyleSheet.absoluteFillObject,
  },
  ratingBlock: {
    position: 'absolute',
    left: '8.2%',
    top: '3.85%',
    width: '25%',
    height: '18%',
    alignItems: 'center',
},
  rating: {
    width: '100%',
    height: '68%',
    color: '#FFFFFF',
    fontSize: 54,
    lineHeight: 58,
    fontWeight: '900',
    textAlign: 'center',
    textShadowColor: '#000000',
    textShadowOffset: {width: 0, height: 2},
    textShadowRadius: 4,
  },
  position: {
    width: '100%',
    height: '32%',
    color: '#FFFFFF',
    fontSize: 20,
    lineHeight: 23,
    fontWeight: '900',
    textAlign: 'center',
  },
  nameBlock: {
    position: 'absolute',
    left: '30%',
    top: '70%',
    width: '57%',
    height: '9%',
    alignItems: 'center',
    justifyContent: 'center',
  },
  name: {
    width: '100%',
    color: '#FFFFFF',
    fontSize: 34,
    lineHeight: 38,
    fontWeight: '900',
    fontStyle: 'italic',
    textAlign: 'center',
    textShadowColor: '#000000',
    textShadowOffset: {width: 0, height: 2},
    textShadowRadius: 4,
  },
  statsRow: {
    position: 'absolute',
    left: '11.3%',
    top: '83.5%',
    width: '77.4%',
    height: '8.1%',
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-around',
  },
  stat: {
    width: '20%',
    alignItems: 'center',
  },
  statLabel: {
    color: '#D4D7DC',
    fontSize: 13,
    lineHeight: 16,
    fontWeight: '800',
  },
  statValue: {
    color: '#FFFFFF',
    fontSize: 22,
    lineHeight: 26,
    fontWeight: '900',
  },
});
