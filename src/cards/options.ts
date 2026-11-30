export const CARD_TIERS = ['standard','club','elite','legacy'] as const;
export type PlayerCardTier = typeof CARD_TIERS[number];
export type Finish = 'standard' | 'bronze' | 'silver' | 'gold';
export const CARD_MIN = {standard:0,club:70,elite:80,legacy:90};
export const FINISHES = {
 standard: {min:0, colors:['#444444','#777777','#444444']},
 bronze: {min:70, colors:['#6e3f1e','#cd7f32','#f3c18f','#8a5224','#d99a5b']},
 silver: {min:80, colors:['#7d8590','#c9ced8','#ffffff','#9aa1ad','#dfe3ea']},
 gold: {min:90, colors:['#8a6a10','#f5b301','#fff1a8','#c48a00','#ffd24d']},
} as const;
export type Appearance = { color: string | null; finish: Finish; shine: boolean };
export const DEFAULT_APPEARANCE: Appearance = {color:null,finish:'standard',shine:true};
export const validColor = (s:string) => /^#[0-9a-f]{6}$/i.test(s);
export const safeTier = (tier:PlayerCardTier | undefined, peak:number):PlayerCardTier => tier && CARD_TIERS.includes(tier) && peak>=CARD_MIN[tier] ? tier : 'standard';
export const safeFinish = (finish:Finish | undefined, peak:number):Finish => finish && Object.prototype.hasOwnProperty.call(FINISHES,finish) && peak>=FINISHES[finish].min ? finish : 'standard';
export const PRESETS = ['#FF6A00','#E53935','#F4C430','#43A047','#00BCD4','#2563EB','#172554','#9333EA','#EC4899','#FFFFFF','#A0A0A0','#171717'];
