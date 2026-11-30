import React from 'react';
import {View, Text, StyleSheet} from 'react-native';
import {LinearGradient} from 'expo-linear-gradient';
import {FINISHES, type Finish, type PlayerCardTier} from '../cards/options';
import type {PlayerCardStats} from './PlayerCard';

export type CareerDetails = {games:number; winRate:string; points:number; rebounds:number; assists:number; university?:string};
type Props = {width:number; tier:PlayerCardTier; finish:Finish; color:string|null; name:string; rating:number|string; position:string; peak:number; stats:PlayerCardStats; career?:CareerDetails};
const metals: Record<PlayerCardTier, [string,string,...string[]]> = {
  standard:['#eeeeee','#55555b','#dddddd','#444449','#eeeeee'],
  club:['#b9eaff','#174a85','#70cfff','#15365e','#b9eaff'],
  elite:['#e9c4ff','#57277c','#c789ff','#35184e','#e9c4ff'],
  legacy:['#fff0ae','#805311','#f6ce64','#63400c','#fff0ae'],
};
const positions: Record<string,string> = {PG:'POINT GUARD',SG:'SHOOTING GUARD',SF:'SMALL FORWARD',PF:'POWER FORWARD',C:'CENTER'};
export function PlayerCardBack({width,tier,finish,color,name,rating,position,peak,stats,career}:Props) {
  const s=width/340;
  const metal=finish==='standard'?metals[tier]:[...FINISHES[finish].colors] as [string,string,...string[]];
  const text=(value:string|number,size:number,style:object={})=><Text numberOfLines={1} adjustsFontSizeToFit style={[{color:'#fff',fontSize:size*s,fontWeight:'800',includeFontPadding:false},style]}>{value}</Text>;
  const rows:[string,string|number][]=[['Points per game',stats.pts],['Rebounds per game',stats.reb],['Assists per game',stats.ast],['Three-point percentage',stats.threePoint],['Field goal percentage',stats.fieldGoal]];
  const rule=<LinearGradient colors={metal} start={{x:0,y:0}} end={{x:1,y:0}} style={{height:Math.max(1,1.5*s),marginVertical:5*s}}/>;
  return <View pointerEvents="none" style={[StyleSheet.absoluteFillObject,{backgroundColor:'#101012',padding:10*s}]}>
    <LinearGradient colors={metal} start={{x:0,y:0}} end={{x:1,y:1}} style={{flex:1,borderRadius:22*s,padding:5*s}}>
      <LinearGradient colors={['#252529','#09090b','#242428']} style={{flex:1,borderRadius:17*s,padding:7*s}}>
        {color && <View style={[StyleSheet.absoluteFillObject,{backgroundColor:color,opacity:.18,borderRadius:17*s}]}/>}
        <View style={{flex:1,borderWidth:Math.max(.5,s),borderColor:metal[2],borderRadius:12*s,paddingHorizontal:12*s,paddingVertical:9*s,justifyContent:'space-between'}}>
          <View style={{alignItems:'center',gap:3*s}}>
            {text('NEXTRUN',18,{color:'#FF6A00',fontStyle:'italic',letterSpacing:3*s})}
            {text(name.toUpperCase(),27,{width:'100%',textAlign:'center'})}
            {text(`${positions[position.toUpperCase()] ?? position.toUpperCase()} · ${rating} OVR`,12,{color:'#bcbcc2',textAlign:'center',width:'100%'})}
            {career?.university ? text(career.university,11,{color:'#bcbcc2',textAlign:'center',width:'100%'}) : null}
          </View>
          {rule}
          {text('CAREER STATISTICS',12,{color:'#bcbcc2',textAlign:'center',letterSpacing:1.5*s})}
          <View style={{gap:4*s}}>{rows.map(([label,value])=><View key={label} style={{flexDirection:'row',alignItems:'center',justifyContent:'space-between',backgroundColor:'rgba(255,255,255,.055)',borderRadius:4*s,height:30*s,paddingHorizontal:8*s}}>{text(label,13,{color:'#ccccd0',flex:1,marginRight:5*s})}{text(value,20,{textAlign:'right',maxWidth:'38%'})}</View>)}</View>
          {rule}
          <View style={{flexDirection:'row',justifyContent:'space-between'}}>{[['PEAK OVR',peak],['GAMES',career?.games??'—'],['WIN %',career?.winRate??'—']].map(([label,value])=><View key={label} style={{width:'32%',alignItems:'center'}}>{text(label,10,{color:'#bcbcc2'})}{text(value,18)}</View>)}</View>
          <View style={{flexDirection:'row',justifyContent:'space-between'}}>{[['TOTAL PTS',career?.points??'—'],['TOTAL REB',career?.rebounds??'—'],['TOTAL AST',career?.assists??'—']].map(([label,value])=><View key={label} style={{width:'32%',alignItems:'center'}}>{text(label,10,{color:'#bcbcc2'})}{text(value,16)}</View>)}</View>
          {rule}
          {text(`${tier.toUpperCase()} EDITION`,11,{color:'#bcbcc2',textAlign:'center',letterSpacing:2*s})}
        </View>
      </LinearGradient>
    </LinearGradient>
  </View>;
}
