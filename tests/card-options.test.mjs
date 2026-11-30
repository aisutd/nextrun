import test from 'node:test';
import assert from 'node:assert/strict';
import {safeTier,safeFinish,validColor,CARD_TIERS} from '../src/cards/options.ts';
test('design and finish thresholds',()=>{for(const [peak,tier,finish] of [[55,'standard','standard'],[70,'club','bronze'],[80,'elite','silver'],[90,'legacy','gold']]){assert.equal(safeTier(tier,peak),tier);assert.equal(safeFinish(finish,peak),finish);if(peak>55){assert.equal(safeTier(tier,peak-1),'standard');assert.equal(safeFinish(finish,peak-1),'standard');}}});
test('all prior rewards stay available when using saved peak',()=>{for(const tier of CARD_TIERS)assert.equal(safeTier(tier,90),tier);for(const f of ['standard','bronze','silver','gold'])assert.equal(safeFinish(f,90),f);});
test('custom color validation',()=>{assert.equal(validColor('#abcdef'),true);assert.equal(validColor('#xyz123'),false);});
