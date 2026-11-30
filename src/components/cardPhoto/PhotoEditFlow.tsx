import React, {useState} from 'react';
import {ActivityIndicator, Pressable, StyleSheet, Text, View} from 'react-native';
import {CARD_MIN} from '../../cards/options';
import {PlayerCard, PlayerCardTier, PlayerCardProps} from '../PlayerCard';
import type {CardPhoto, CardPhotoTransform} from '../../types/cardPhoto';
import {DEFAULT_CARD_PHOTO_TRANSFORM} from '../../types/cardPhoto';
import {
  normalizePlayerPhoto,
  pickPlayerPhoto,
  validatePlayerPhoto,
} from '../../services/cardPhotoService';
import {CutoutRefineEditor} from './CutoutRefineEditor';
import {PhotoPositioner} from './PhotoPositioner';

type Step = 'choose' | 'removing' | 'refine' | 'position' | 'preview';

type Props = {
  previewProps: PlayerCardProps;
  initialTier: PlayerCardTier;
  initialPhoto?: CardPhoto | null;
  removeBackground?: (normalizedPhotoUri: string) => Promise<string>;
  onSave: (photo: CardPhoto, tier: PlayerCardTier) => void | Promise<void>;
  onCancel?: () => void;
};

const TIERS: PlayerCardTier[] = ['standard', 'club', 'elite', 'legacy'];

export function PhotoEditFlow({
  initialPhoto,
  previewProps,
  initialTier,
  removeBackground,
  onSave,
  onCancel,
}: Props) {
  const [step, setStep] = useState<Step>(initialPhoto ? 'preview' : 'choose');
  const [photo, setPhoto] = useState<CardPhoto | null>(initialPhoto ?? null);
  const [tier, setTier] = useState<PlayerCardTier>(initialTier);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const choosePhoto = async () => {
    try {
      setError(null);
      const picked = await pickPlayerPhoto();
      if (!picked) return;

      const validationError = validatePlayerPhoto(picked.width, picked.height);
      if (validationError) {
        setError(validationError);
        return;
      }

      const originalUri = await normalizePlayerPhoto(
        picked.uri,
        picked.width,
        picked.height,
      );

      const next: CardPhoto = {
        originalUri,
        cutoutUri: null,
        mode: 'framed',
        transform: DEFAULT_CARD_PHOTO_TRANSFORM,
        updatedAt: Date.now(),
      };
      setPhoto(next);

      if (!removeBackground) {
        setStep('position');
        return;
      }

      setStep('removing');
      try {
        const cutoutUri = await removeBackground(originalUri);
        setPhoto({...next, cutoutUri, mode: 'cutout'});
        setStep('refine');
      } catch (caught) {
        console.error('Background removal failed', caught);
        const detail = caught instanceof Error ? ` (${caught.message})` : '';
        setError(`Background removal failed${detail}. You can retry or use the normal photo.`);
        setStep('choose');
      }
    } catch (caught) {
      setError(
        caught instanceof Error && caught.message === 'PERMISSION_DENIED'
          ? 'Photo permission is required.'
          : 'The photo could not be opened.',
      );
      setStep('choose');
    }
  };

  const useFramedFallback = () => {
    if (!photo) return;
    setPhoto({...photo, cutoutUri: null, mode: 'framed'});
    setError(null);
    setStep('position');
  };

  const applyTransform = (transform: CardPhotoTransform) => {
    if (!photo) return;
    setPhoto({...photo, transform, updatedAt: Date.now()});
    setStep('preview');
  };

  const save = async () => {
    if (!photo) return;
    setSaving(true);
    setError(null);
    try {
      await onSave({...photo, updatedAt: Date.now()}, tier);
    } catch {
      setError('The photo could not be saved. Please try again.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <View style={styles.container}>
      <Text style={styles.title}>PLAYER PHOTO</Text>

      {step === 'choose' && (
        <View>
          <Text style={styles.help}>
            Use a clear vertical photo with one person, good lighting, and as much of the body visible as possible.
          </Text>
          <PrimaryButton title="CHOOSE PHOTO" onPress={choosePhoto} />
          {photo && <SecondaryButton title="USE PHOTO WITHOUT CUTOUT" onPress={useFramedFallback} />}
        </View>
      )}

      {step === 'removing' && (
        <View style={styles.loading}>
          <ActivityIndicator color="#F5A623" size="large" />
          <Text style={styles.help}>Removing the background…</Text>
        </View>
      )}

      {step === 'refine' && photo?.cutoutUri && (
        <CutoutRefineEditor
          originalUri={photo.originalUri}
          cutoutUri={photo.cutoutUri}
          width={300}
          height={400}
          onSkip={() => setStep('position')}
          onDone={refinedPngUri => {
            setPhoto({...photo, cutoutUri: refinedPngUri, mode: 'cutout'});
            setStep('position');
          }}
        />
      )}

      {step === 'position' && photo && (
        <PhotoPositioner
          photo={photo}
          width={300}
          height={365}
          onSave={applyTransform}
        />
      )}

      {step === 'preview' && photo && (
        <View>
          <View style={styles.tiers}>
            {TIERS.map(item => (
              <Pressable
                key={item}
                disabled={(previewProps.peak ?? 55) < CARD_MIN[item]}
                onPress={() => setTier(item)}
                style={[styles.tier, tier === item && styles.tierActive]}>
                <Text style={[styles.tierText, tier === item && styles.tierTextActive]}>
                  {item.toUpperCase()}{(previewProps.peak ?? 55)<CARD_MIN[item] ? ` · ${CARD_MIN[item]} OVR` : ""}
                </Text>
              </Pressable>
            ))}
          </View>

          <View style={styles.cardPreview}>
            <PlayerCard
              {...previewProps}
              tier={tier}
              photo={photo}
            />
          </View>

          <PrimaryButton title={saving ? 'SAVING…' : 'SAVE PHOTO'} onPress={save} disabled={saving} />
          <SecondaryButton title="MOVE OR ZOOM" onPress={() => setStep('position')} />
          <SecondaryButton title="CHOOSE ANOTHER PHOTO" onPress={() => setStep('choose')} />
        </View>
      )}

      {error && <Text style={styles.error}>{error}</Text>}
      {onCancel && <SecondaryButton title="CANCEL" onPress={onCancel} />}
    </View>
  );
}

function PrimaryButton({
  title,
  onPress,
  disabled = false,
}: {
  title: string;
  onPress: () => void;
  disabled?: boolean;
}) {
  return (
    <Pressable disabled={disabled} onPress={onPress} style={[styles.primary, disabled && styles.disabled]}>
      <Text style={styles.primaryText}>{title}</Text>
    </Pressable>
  );
}

function SecondaryButton({title, onPress}: {title: string; onPress: () => void}) {
  return (
    <Pressable onPress={onPress} style={styles.secondary}>
      <Text style={styles.secondaryText}>{title}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  container: {backgroundColor: '#101116', padding: 16, borderRadius: 18},
  title: {color: '#FFFFFF', fontSize: 22, fontWeight: '900', fontStyle: 'italic', marginBottom: 12},
  help: {color: '#B7BCC5', lineHeight: 20, textAlign: 'center', marginVertical: 12},
  loading: {alignItems: 'center', paddingVertical: 36},
  tiers: {flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginBottom: 14},
  tier: {borderWidth: 1, borderColor: '#535A66', borderRadius: 10, paddingVertical: 8, paddingHorizontal: 10},
  tierActive: {backgroundColor: '#F5A623', borderColor: '#F5A623'},
  tierText: {color: '#FFFFFF', fontSize: 11, fontWeight: '800'},
  tierTextActive: {color: '#171008'},
  cardPreview: {width: "100%", maxWidth: 290, alignSelf: 'center'},
  primary: {minHeight: 48, borderRadius: 12, backgroundColor: '#F5A623', alignItems: 'center', justifyContent: 'center', marginTop: 12},
  primaryText: {color: '#171008', fontWeight: '900'},
  secondary: {minHeight: 46, borderRadius: 12, borderWidth: 1, borderColor: '#535A66', alignItems: 'center', justifyContent: 'center', marginTop: 10},
  secondaryText: {color: '#FFFFFF', fontWeight: '800'},
  disabled: {opacity: 0.55},
  error: {color: '#FF7A7A', textAlign: 'center', marginTop: 12},
});
