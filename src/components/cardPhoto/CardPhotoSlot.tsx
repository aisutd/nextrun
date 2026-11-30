import React, {useState} from 'react';
import {Image, ImageSourcePropType, StyleSheet, View} from 'react-native';
import {LinearGradient} from 'expo-linear-gradient';
import type {CardPhoto} from '../../types/cardPhoto';

type Props = {
  photo?: CardPhoto | null;
  fallbackPhoto?: ImageSourcePropType;
};

export function CardPhotoSlot({photo, fallbackPhoto}: Props) {
  const [slot, setSlot] = useState({width: 0, height: 0});

  if (!photo || (!photo.cutoutUri && !photo.originalUri)) {
    return fallbackPhoto ? (
      <Image source={fallbackPhoto} resizeMode="contain" style={styles.image} />
    ) : null;
  }

  const sourceUri =
    photo.mode === 'cutout' && photo.cutoutUri
      ? photo.cutoutUri
      : photo.originalUri;

  const image = (
    <Image
      source={{uri: sourceUri}}
      resizeMode={photo.mode === 'cutout' ? 'contain' : 'cover'}
      style={[
        styles.image,
        {
          transform: [
            {translateX: photo.transform.x * slot.width},
            {translateY: photo.transform.y * slot.height},
            {scale: photo.transform.scale},
          ],
        },
      ]}
    />
  );

  return (
    <View
      onLayout={event => setSlot(event.nativeEvent.layout)}
      style={styles.fill}>
      {image}
      {photo.mode === 'framed' && (
        <LinearGradient
          colors={['rgba(0,0,0,0.35)', 'rgba(0,0,0,0)', 'rgba(0,0,0,0.72)']}
          style={StyleSheet.absoluteFill}
        />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  fill: {
    width: '100%',
    height: '100%',
    overflow: 'hidden',
  },
  image: {
    width: '100%',
    height: '100%',
  },
});
