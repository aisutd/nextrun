// Small adapter so the live camera / upload / results code speaks this app's design system.
// Label, Row, Card, Button, Badge, Progress and Scene keep the props that code uses, but draw with
// the components and colors from ../components/ui and ../theme/tokens.
import React, { useSyncExternalStore } from "react";
import {
  Text,
  View,
  type StyleProp,
  type TextStyle,
  type ViewStyle,
} from "react-native";
import { useApp } from "../state/AppContext";
import {
  Art,
  Bar,
  Button as UiButton,
  Card as UiCard,
  T,
} from "../components/ui";
import { accent, typography } from "../theme/tokens";

export function useTheme() {
  const { colors, data } = useApp(),
    light = data.theme === "light";
  return {
    light,
    accent,
    on: "#fff",
    bg: colors.bg,
    surface: colors.surface,
    surface2: colors.secondary,
    border: colors.border,
    text: colors.text,
    muted: colors.muted,
  };
}

export function Label({
  children,
  kind = "body",
  style,
  numberOfLines,
}: {
  children?: React.ReactNode;
  kind?: "body" | "muted" | "mono" | "hud" | "h1" | "h2" | "h3";
  style?: StyleProp<TextStyle>;
  numberOfLines?: number;
}) {
  return (
    <T kind={kind} style={style} numberOfLines={numberOfLines}>
      {children}
    </T>
  );
}

export function Row({
  children,
  between = false,
  style,
}: {
  children: React.ReactNode;
  between?: boolean;
  style?: StyleProp<ViewStyle>;
}) {
  return (
    <View
      style={[
        { flexDirection: "row", alignItems: "center", gap: 10 },
        between && { justifyContent: "space-between" },
        style,
      ]}
    >
      {children}
    </View>
  );
}

export function Card({
  children,
  style,
}: {
  children: React.ReactNode;
  style?: StyleProp<ViewStyle>;
}) {
  return <UiCard style={style}>{children}</UiCard>;
}

export function Button({
  children,
  onPress,
  primary = false,
  disabled = false,
  style,
  textStyle,
  label,
}: {
  children: React.ReactNode;
  onPress?: () => void;
  primary?: boolean;
  disabled?: boolean;
  style?: StyleProp<ViewStyle>;
  textStyle?: StyleProp<TextStyle>;
  label?: string;
}) {
  const t = useTheme();
  return (
    <UiButton
      onPress={onPress}
      primary={primary}
      disabled={disabled}
      style={style}
      label={label}
    >
      {typeof children === "string" ? (
        <Text
          allowFontScaling={false}
          style={[
            {
              fontFamily: typography.semibold,
              fontSize: 15,
              textAlign: "center",
              color: primary ? "#fff" : t.text,
            },
            textStyle,
          ]}
        >
          {children}
        </Text>
      ) : (
        children
      )}
    </UiButton>
  );
}

export function Badge({
  children,
  style,
}: {
  children: React.ReactNode;
  style?: StyleProp<TextStyle>;
}) {
  return (
    <Text
      allowFontScaling={false}
      style={[
        {
          fontFamily: typography.mono,
          fontSize: 10,
          color: accent,
          borderWidth: 1,
          borderColor: "rgba(255,106,0,.35)",
          backgroundColor: "rgba(255,106,0,.15)",
          borderRadius: 20,
          paddingVertical: 3,
          paddingHorizontal: 8,
          overflow: "hidden",
          alignSelf: "flex-start",
        },
        style,
      ]}
    >
      {children}
    </Text>
  );
}

/** value is 0–100 */
export function Progress({ value }: { value: number }) {
  return <Bar value={value / 100} />;
}

export function Scene({
  name,
  children,
  style,
}: {
  name: string;
  children?: React.ReactNode;
  style?: StyleProp<ViewStyle>;
}) {
  return (
    <View style={[{ overflow: "hidden" }, style]}>
      <Art name={name} />
      <View style={{ position: "absolute", inset: 0 }}>{children}</View>
    </View>
  );
}

// Camera screen state shared by the Live / Upload / Library tabs. It lives in memory for the whole
// app session, so leaving the camera and coming back keeps the upload that is being analyzed.
export type LiveState = {
  cameraTab: string;
  mode: string;
  recording: boolean;
  uploading: boolean;
  startedAt: number;
  gameId: string;
  uploadName: string;
};
let live: LiveState = {
  cameraTab: "Live",
  mode: "Casual Pickup",
  recording: false,
  uploading: false,
  startedAt: 0,
  gameId: "",
  uploadName: "",
};
const listeners = new Set<() => void>();
function patch(p: Partial<LiveState>) {
  live = { ...live, ...p };
  listeners.forEach((l) => l());
}
function subscribe(l: () => void) {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
}
export function useLive() {
  const s = useSyncExternalStore(subscribe, () => live);
  return { s, patch };
}
