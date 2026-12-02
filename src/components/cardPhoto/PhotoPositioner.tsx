import React from 'react';
import {Image, Pressable, StyleSheet, Text, View} from 'react-native';
import {Gesture, GestureDetector} from 'react-native-gesture-handler';
import Animated, {
  useAnimatedStyle,
  useSharedValue,
} from 'react-native-reanimated';
import type {CardPhoto, CardPhotoTransform} from '../../types/cardPhoto';

type Props = {
  photo: CardPhoto;
  width: number;
  height: number;
  onSave: (transform: CardPhotoTransform) => void;
};

const clamp = (value: number, min: number, max: number) =>
  Math.min(Math.max(value, min), max);

export function PhotoPositioner({photo, width, height, onSave}: Props) {
  const scale = useSharedValue(photo.transform.scale);
  const translateX = useSharedValue(photo.transform.x * width);
  const translateY = useSharedValue(photo.transform.y * height);

  const pan = Gesture.Pan().onChange(event => {
    translateX.value = clamp(
      translateX.value + event.changeX,
      -width * 0.5,
      width * 0.5,
    );
    translateY.value = clamp(
      translateY.value + event.changeY,
      -height * 0.5,
      height * 0.5,
    );
  });

  const pinch = Gesture.Pinch().onChange(event => {
    scale.value = clamp(scale.value * event.scaleChange, 0.6, 2.5);
  });

  const animatedStyle = useAnimatedStyle(() => ({
    transform: [
      {translateX: translateX.value},
      {translateY: translateY.value},
      {scale: scale.value},
    ],
  }));

  const save = () =>
    onSave({
      scale: scale.value,
      x: translateX.value / width,
      y: translateY.value / height,
    });

  return (
    <View>
      <View style={[styles.slot, {width, height}]}>
        <GestureDetector gesture={Gesture.Simultaneous(pan, pinch)}>
          <Animated.View style={[styles.photoLayer, {width, height}, animatedStyle]}>
            <Image
              source={{uri: photo.cutoutUri ?? photo.originalUri}}
              resizeMode={photo.mode === 'cutout' ? 'contain' : 'cover'}
              style={{width, height}}
            />
          </Animated.View>
        </GestureDetector>
      </View>
      <Text style={styles.hint}>Drag to move. Pinch with two fingers to zoom.</Text>
      <Pressable onPress={save} style={styles.button}>
        <Text style={styles.buttonText}>SAVE POSITION</Text>
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  slot: {overflow: 'hidden', backgroundColor: '#171717'},
  photoLayer: {justifyContent: 'flex-end'},
  hint: {color: '#B7BCC5', textAlign: 'center', marginTop: 10},
  button: {
    minHeight: 48,
    borderRadius: 12,
    backgroundColor: '#F5A623',
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 12,
  },
  buttonText: {color: '#171008', fontWeight: '900'},
});
