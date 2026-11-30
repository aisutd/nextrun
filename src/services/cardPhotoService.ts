import * as ImagePicker from 'expo-image-picker';
import * as ImageManipulator from 'expo-image-manipulator';

export type PickedPlayerPhoto = {
  uri: string;
  width: number;
  height: number;
};

export async function pickPlayerPhoto(): Promise<PickedPlayerPhoto | null> {
  const permission = await ImagePicker.requestMediaLibraryPermissionsAsync();
  if (!permission.granted) {
    throw new Error('PERMISSION_DENIED');
  }

  const result = await ImagePicker.launchImageLibraryAsync({
    mediaTypes: ['images'],
    quality: 1,
    allowsEditing: false,
  });

  if (result.canceled) return null;
  const asset = result.assets[0];
  if (!asset) return null;

  return {uri: asset.uri, width: asset.width, height: asset.height};
}

export function validatePlayerPhoto(width: number, height: number): string | null {
  if (Math.min(width, height) < 600) {
    return 'Photo is too small. Choose a clearer photo.';
  }
  if (width > height * 1.2) {
    return 'Choose a vertical photo showing one player.';
  }
  return null;
}

export async function normalizePlayerPhoto(
  uri: string,
  width: number,
  height: number,
): Promise<string> {
  const maxDimension = 1600;
  const actions: ImageManipulator.Action[] =
    Math.max(width, height) > maxDimension
      ? [
          {
            resize:
              width >= height
                ? {width: maxDimension}
                : {height: maxDimension},
          },
        ]
      : [];

  const normalized = await ImageManipulator.manipulateAsync(uri, actions, {
    compress: 0.9,
    format: ImageManipulator.SaveFormat.JPEG,
  });
  return normalized.uri;
}

export async function requestCutoutFromBackend(
  originalUri: string,
  endpoint: string,
  authToken?: string,
): Promise<string> {
  if (!endpoint) throw new Error('BACKGROUND_REMOVAL_NOT_CONFIGURED');

  const form = new FormData();
  form.append('image', {
    uri: originalUri,
    name: 'player-photo.jpg',
    type: 'image/jpeg',
  } as unknown as Blob);

  const response = await fetch(endpoint, {
    method: 'POST',
    headers: authToken ? {Authorization: `Bearer ${authToken}`} : undefined,
    body: form,
  });

  if (!response.ok) throw new Error('CUTOUT_FAILED');
  const data = (await response.json()) as {cutoutUrl?: string};
  if (!data.cutoutUrl) throw new Error('CUTOUT_FAILED');
  return data.cutoutUrl;
}
