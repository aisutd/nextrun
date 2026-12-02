import React, {useMemo, useState} from 'react';
import {Pressable, StyleSheet, Text, View} from 'react-native';
import {
  Canvas,
  Group,
  Image as SkiaImage,
  Path,
  Skia,
  SkPath,
  useCanvasRef,
  useImage,
} from '@shopify/react-native-skia';
import {Gesture, GestureDetector} from 'react-native-gesture-handler';
import {File, Paths} from 'expo-file-system';

type Stroke = {path: SkPath; mode: 'erase' | 'restore'; width: number};

type Props = {
  originalUri: string;
  cutoutUri: string;
  width: number;
  height: number;
  onDone: (refinedPngUri: string) => void;
  onSkip: () => void;
};

export function CutoutRefineEditor({
  originalUri,
  cutoutUri,
  width,
  height,
  onDone,
  onSkip,
}: Props) {
  const original = useImage(originalUri);
  const cutout = useImage(cutoutUri);
  const canvasRef = useCanvasRef();
  const [mode, setMode] = useState<'erase' | 'restore'>('erase');
  const [brushSize, setBrushSize] = useState(28);
  const [strokes, setStrokes] = useState<Stroke[]>([]);
  const [activeStroke, setActiveStroke] = useState<Stroke | null>(null);

  const gesture = useMemo(
    () =>
      Gesture.Pan()
        .runOnJS(true)
        .minDistance(0)
        .onStart(event => {
          const path = Skia.PathBuilder.Make().moveTo(event.x, event.y).build();
          setActiveStroke({path, mode, width: brushSize});
        })
        .onUpdate(event => {
          setActiveStroke(current => {
            if (!current) return current;
            const next = Skia.PathBuilder.MakeFromPath(current.path).lineTo(event.x, event.y).build();
            return {...current, path: next};
          });
        })
        .onEnd(() => {
          setActiveStroke(current => {
            if (current) setStrokes(previous => [...previous, current]);
            return null;
          });
        }),
    [brushSize, mode],
  );

  const save = async () => {
    const snapshot = canvasRef.current?.makeImageSnapshot();
    if (!snapshot) return;
    const bytes = snapshot.encodeToBytes();
    const output = new File(Paths.cache, `refined_${Date.now()}.png`);
    output.create({overwrite: true});
    output.write(bytes);
    onDone(output.uri);
  };

  if (!original || !cutout) {
    return <Text style={styles.status}>Loading photo editor…</Text>;
  }

  const visibleStrokes = activeStroke ? [...strokes, activeStroke] : strokes;

  return (
    <View>
      <View style={[styles.checker, {width, height}]} />
      <GestureDetector gesture={gesture}>
        <Canvas ref={canvasRef} style={[styles.canvas, {width, height}]}>
          <Group layer>
            <SkiaImage image={cutout} x={0} y={0} width={width} height={height} fit="contain" />
            {visibleStrokes.map((stroke, index) => (
              <Path
                key={index}
                path={stroke.path}
                style="stroke"
                strokeWidth={stroke.width}
                strokeCap="round"
                strokeJoin="round"
                color="white"
                blendMode={stroke.mode === 'erase' ? 'clear' : 'srcOver'}
              />
            ))}
            <SkiaImage
              image={original}
              x={0}
              y={0}
              width={width}
              height={height}
              fit="contain"
              blendMode="srcIn"
            />
          </Group>
        </Canvas>
      </GestureDetector>

      <View style={styles.toolbar}>
        <Tool title="ERASE" active={mode === 'erase'} onPress={() => setMode('erase')} />
        <Tool title="RESTORE" active={mode === 'restore'} onPress={() => setMode('restore')} />
        <Tool title="BRUSH −" onPress={() => setBrushSize(value => Math.max(8, value - 8))} />
        <Tool title="BRUSH +" onPress={() => setBrushSize(value => Math.min(80, value + 8))} />
        <Tool title="UNDO" onPress={() => setStrokes(value => value.slice(0, -1))} />
      </View>
      <View style={styles.actions}>
        <Tool title="SKIP" onPress={onSkip} />
        <Tool title="DONE" active onPress={save} />
      </View>
    </View>
  );
}

function Tool({
  title,
  active = false,
  onPress,
}: {
  title: string;
  active?: boolean;
  onPress: () => void;
}) {
  return (
    <Pressable onPress={onPress} style={[styles.tool, active && styles.toolActive]}>
      <Text style={[styles.toolText, active && styles.toolTextActive]}>{title}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  checker: {backgroundColor: '#30343A'},
  canvas: {position: 'absolute', top: 0, left: 0},
  status: {color: '#FFFFFF', textAlign: 'center', padding: 24},
  toolbar: {flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 12},
  actions: {flexDirection: 'row', gap: 8, marginTop: 12},
  tool: {
    minHeight: 44,
    paddingHorizontal: 12,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: '#535A66',
    alignItems: 'center',
    justifyContent: 'center',
  },
  toolActive: {backgroundColor: '#F5A623', borderColor: '#F5A623'},
  toolText: {color: '#FFFFFF', fontWeight: '800'},
  toolTextActive: {color: '#171008'},
});
